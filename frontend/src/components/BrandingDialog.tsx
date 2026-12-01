/** Réglage du logo d'entreprise optionnel affiché au-dessus du nom du cluster sur le tableau de bord. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import { Modal } from "./Modal";
import { Button, Field, Notice } from "./ui";

const MAX_FILE_BYTES = 250_000;
const ALLOWED_MIME = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
const MIN_H = 20;
const MAX_H = 200;

export function BrandingDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["branding"],
    queryFn: () => api<{ logo_url: string | null; logo_height?: number }>("/api/branding"),
  });
  const [url, setUrl] = useState("");
  const [height, setHeight] = useState(48);
  const [fileName, setFileName] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [imgErr, setImgErr] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (q.data) {
      setUrl(q.data.logo_url ?? "");
      setHeight(q.data.logo_height ?? 48);
    }
  }, [q.data]);

  const save = useMutation({
    mutationFn: ({ logoUrl, logoHeight }: { logoUrl: string | null; logoHeight: number }) =>
      api<{ logo_url: string | null; logo_height: number }>("/api/branding", {
        method: "PUT",
        body: { logo_url: logoUrl, logo_height: logoHeight },
      }),
    onSuccess: (res) => {
      qc.setQueryData(["branding"], res);
      onClose();
    },
    onError: (e) => setErr((e as Error).message),
  });

  const startResize = (e: React.PointerEvent<HTMLButtonElement>) => {
    e.preventDefault();
    const startY = e.clientY;
    const startH = height;
    const onMove = (ev: PointerEvent) => {
      const next = Math.max(MIN_H, Math.min(MAX_H, Math.round(startH + (ev.clientY - startY))));
      setHeight(next);
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  const handleFile = (file: File | undefined) => {
    if (!file) return;
    if (!ALLOWED_MIME.has(file.type)) {
      setErr(tr("Format non supporté : utilise PNG, JPEG, WebP ou GIF."));
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      setErr(tr("Image trop volumineuse (max 250 Ko)."));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setUrl(reader.result);
        setFileName(file.name);
        setImgErr(false);
        setErr(null);
      }
    };
    reader.readAsDataURL(file);
  };

  const preview = url.trim();

  return (
    <Modal
      title={tr("Logo de l'entreprise")}
      subtitle={tr("Affiché au-dessus du nom du cluster sur le tableau de bord. Laisse vide pour garder l'affichage par défaut.")}
      onClose={onClose}
      onSubmit={() => { setErr(null); save.mutate({ logoUrl: preview || null, logoHeight: height }); }}
      submitLabel={tr("Enregistrer")}
      busy={save.isPending}
      error={err}
    >
      <div
        role="button"
        tabIndex={0}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); inputRef.current?.click(); } }}
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => { e.preventDefault(); setDragging(false); handleFile(e.dataTransfer.files?.[0]); }}
        className={`flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-xl border-2 border-dashed p-5 text-center transition ${
          dragging ? "border-accent bg-accent/10" : "border-line bg-surface2/40 hover:border-accent/60 hover:bg-surface2/70"
        }`}
      >
        <input
          ref={inputRef}
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          className="hidden"
          onChange={(e) => handleFile(e.target.files?.[0])}
        />
        <p className="text-sm font-medium text-fg">
          {dragging ? tr("Dépose l'image ici") : tr("Glisse une image ici ou clique pour parcourir")}
        </p>
        <p className="text-xs text-muted">
          {fileName ? tr("Fichier sélectionné : {name}", { name: fileName }) : tr("PNG, JPEG, WebP ou GIF · max 250 Ko")}
        </p>
      </div>

      <Field
        label={tr("Ou URL du logo (https://…)")}
        value={url}
        onChange={(e) => { setUrl(e.target.value); setFileName(null); setImgErr(false); setErr(null); }}
        placeholder={"https://exemple.fr/logo.png"}
      />

      <div className="space-y-2 rounded-xl border border-line bg-surface2/50 p-3">
        <div className="flex items-center justify-between text-xs text-muted">
          <span>{tr("Aperçu (glisse le coin pour redimensionner)")}</span>
          {preview && !imgErr && <span className="tabular-nums">{height} px</span>}
        </div>
        {preview ? (
          imgErr ? (
            <p className="text-xs text-danger">{tr("Impossible de charger l'image depuis cette URL (protection du site ou URL invalide). Importe plutôt le fichier ci-dessus.")}</p>
          ) : (
            <div className="relative inline-block rounded-lg border border-dashed border-accent/40 p-1">
              <img
                src={preview}
                alt={tr("Aperçu du logo")}
                onError={() => setImgErr(true)}
                draggable={false}
                style={{ height: `${height}px`, maxWidth: "100%" }}
                className="w-auto select-none object-contain"
              />
              <button
                type="button"
                onPointerDown={startResize}
                title={tr("Glisser pour redimensionner")}
                aria-label={tr("Glisser pour redimensionner")}
                className="absolute -bottom-1.5 -right-1.5 size-3.5 cursor-ns-resize rounded-sm border border-accentfg bg-accent shadow"
              />
            </div>
          )
        ) : (
          <p className="text-xs italic text-muted">{tr("Aucun logo défini (affichage standard).")}</p>
        )}
        <p className="text-base font-semibold tracking-tight">{"Enzo-Cluster"}</p>
      </div>

      {preview && !imgErr && (
        <div className="flex items-center gap-3 text-xs">
          <span className="text-muted">{tr("Taille")}</span>
          <input
            type="range"
            min={MIN_H}
            max={MAX_H}
            value={height}
            onChange={(e) => setHeight(Number(e.target.value))}
            aria-label={tr("Taille du logo")}
            className="flex-1 accent-accent"
          />
          <button type="button" onClick={() => setHeight(48)} className="text-muted hover:text-fg">
            {tr("Réinitialiser")}
          </button>
        </div>
      )}

      {preview && (
        <div>
          <Button type="button" variant="ghost" onClick={() => { setUrl(""); setFileName(null); setImgErr(false); setErr(null); }} className="!px-3 !py-1.5 text-xs text-danger">
            {tr("Retirer le logo")}
          </Button>
        </div>
      )}
      {q.error && <Notice kind="error">{(q.error as Error).message}</Notice>}
    </Modal>
  );
}
