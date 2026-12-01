/** Réglage du logo d'entreprise optionnel affiché au-dessus du nom du cluster sur le tableau de bord. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { tr } from "../lib/i18n";
import { Modal } from "./Modal";
import { Button, Field, Notice } from "./ui";

const MAX_FILE_BYTES = 250_000;
const ALLOWED_MIME = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);

export function BrandingDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["branding"],
    queryFn: () => api<{ logo_url: string | null }>("/api/branding"),
  });
  const [url, setUrl] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [imgErr, setImgErr] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (q.data) setUrl(q.data.logo_url ?? "");
  }, [q.data]);

  const save = useMutation({
    mutationFn: (logoUrl: string | null) =>
      api<{ logo_url: string | null }>("/api/branding", { method: "PUT", body: { logo_url: logoUrl } }),
    onSuccess: (res) => {
      qc.setQueryData(["branding"], res);
      onClose();
    },
    onError: (e) => setErr((e as Error).message),
  });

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
      onSubmit={() => { setErr(null); save.mutate(preview || null); }}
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

      <div className="space-y-1.5 rounded-xl border border-line bg-surface2/50 p-3">
        <p className="text-xs text-muted">{tr("Aperçu")}</p>
        {preview ? (
          imgErr ? (
            <p className="text-xs text-danger">{tr("Impossible de charger l'image depuis cette URL (protection du site ou URL invalide). Importe plutôt le fichier ci-dessus.")}</p>
          ) : (
            <img src={preview} alt={tr("Aperçu du logo")} onError={() => setImgErr(true)} className="max-h-12 max-w-[220px] object-contain" />
          )
        ) : (
          <p className="text-xs italic text-muted">{tr("Aucun logo défini (affichage standard).")}</p>
        )}
        <p className="text-base font-semibold tracking-tight">{"Enzo-Cluster"}</p>
      </div>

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
