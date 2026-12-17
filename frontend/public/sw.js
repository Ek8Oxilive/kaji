/** Secours de navigation sans stockage. Aucune interception des API, formulaires, sessions ou flux. */
self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.mode !== "navigate" || request.method !== "GET" || url.origin !== self.location.origin ||
      url.pathname !== "/" || url.search) return;
  event.respondWith(fetch(request).catch(() => {
    // Le dictionnaire React est indisponible à froid. Aucun contenu provenant de la session.
    const en = /^en/i.test(self.navigator.language);
    const message = en ? "Kaji is unreachable. Check your connection." : "Kaji est inaccessible. Vérifiez la connexion.";
    return new Response(`<!doctype html><html lang="${en ? "en" : "fr"}"><meta charset="utf-8">
      <meta name="viewport" content="width=device-width,initial-scale=1"><title>Kaji</title>
      <style>body{background:#111826;color:#e6edf7;font:18px system-ui;margin:12vh 8vw}a{color:#38bdf8;display:inline-block;padding:12px 0}</style>
      <h1>Kaji</h1><p>${message}</p><a href="/">${en ? "Retry" : "Réessayer"}</a></html>`,
      { status: 503, headers: { "Content-Type": "text/html;charset=utf-8", "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'" } });
  }));
});
