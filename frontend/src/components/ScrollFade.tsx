import { useEffect, useRef, type ReactNode } from "react";

/**
 * Zone défilable du menu SANS barre de défilement (molette, tactile et clavier restent natifs) : un fondu en haut ou en bas, seulement quand il reste
 * du contenu de ce côté (`.nav-scroll` dans `index.css`). `current` : quand il change, l'élément `aria-current="page"` est ramené dans la zone visible.
 */
export function ScrollFade({ current, className = "", children }: { current?: string; className?: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest" });
  }, [current]);
  useEffect(() => {                                  // à chaque rendu : le contenu peut changer (compte restreint, langue)
    const el = ref.current;
    if (!el) return;
    const update = () => {
      el.toggleAttribute("data-more-above", el.scrollTop > 1);
      el.toggleAttribute("data-more-below", el.scrollHeight - el.scrollTop - el.clientHeight > 1);
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const sizes = new ResizeObserver(update);        // hauteur de la fenêtre ou du contenu
    sizes.observe(el);
    Array.from(el.children).forEach((c) => sizes.observe(c));
    return () => { el.removeEventListener("scroll", update); sizes.disconnect(); };
  });
  return <div ref={ref} className={`nav-scroll min-h-0 ${className}`}>{children}</div>;
}
