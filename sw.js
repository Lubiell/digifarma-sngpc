/* FARMÁCIA — SNGPC: service worker
   Casca em cache para o app abrir offline. Dados nunca são cacheados:
   o Firebase cuida da fila offline e sincroniza quando a conexão volta. */
/* O fetch aqui e rede-primeiro: online, o app sempre vem da rede; o cache
   so entra offline. Trocar esta versao ainda vale: o activate apaga todo
   cache cujo nome nao seja este, e o navegador so reinstala o service
   worker quando este arquivo muda. */
const VERSAO = 'farmacia-sngpc-v54';
const ESPERA_REDE_MS = 4000;
const CASCA = [
  './',
  './index.html',
  './app.js',
  './estilo.css',
  './manifest.json',
  './laboratorios.json',
  './icon-180.png',
  './icon-192.png',
  './icon-512.png'
];

self.addEventListener('install', (e) => {
  // cache: 'reload' passa por cima do cache HTTP do navegador: sem isso a
  // versao nova podia guardar o app.js velho que o navegador ainda tinha
  e.waitUntil(caches.open(VERSAO)
    .then((c) => c.addAll(CASCA.map((u) => new Request(u, { cache: 'reload' }))))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      // só o cache deste app: o módulo de receitas mora no mesmo endereço
      // (lubiell.github.io), e o cache é do endereço, não da pasta
      .then((chaves) => Promise.all(chaves
        .filter((k) => k.startsWith('farmacia-sngpc-') && k !== VERSAO)
        .map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET') return;
  // Firebase e CDN sempre pela rede
  if (url.origin !== self.location.origin) return;
  // Rede primeiro: com cache-first o celular ficava com o app.js velho para
  // sempre. O cache entra offline, e tambem quando a rede demora mais que
  // ESPERA_REDE_MS (sinal fraco no balcao: "conectado", mas sem resposta).
  const pedido = e.request;
  const rede = fetch(pedido).then((resp) => {
    if (resp && resp.status === 200) {
      const copia = resp.clone();
      e.waitUntil(caches.open(VERSAO).then((c) => c.put(pedido, copia)).catch(() => {}));
    }
    return resp;
  });
  const reserva = () => caches.match(pedido).then((achado) => achado
    || (pedido.mode === 'navigate' ? caches.match('./index.html') : null)
  ).then((r) => r || Response.error());
  e.respondWith(new Promise((resolver) => {
    let feito = false;
    const usar = (r) => { if (!feito) { feito = true; resolver(r); } };
    rede.then(usar, () => reserva().then(usar));
    setTimeout(() => caches.match(pedido).then((achado) => { if (achado) usar(achado); }), ESPERA_REDE_MS);
  }));
});

/* Avisos do agente (Firebase Cloud Messaging). O FCM entrega a mensagem
   como Web Push; quem mostra e este handler, sem o SDK do Firebase aqui.
   O agente manda o texto em notification (webpush) e repete em data:
   o que vier, vira aviso. Push sem aviso visivel o navegador nao aceita. */
function avisoDoPush(dados) {
  const n = (dados && dados.notification) || {};
  const d = (dados && dados.data) || {};
  return {
    titulo: n.title || d.titulo || 'Farmácia SNGPC',
    texto: n.body || d.texto || 'Há pendências no SNGPC.'
  };
}

self.addEventListener('push', (e) => {
  let dados = {};
  try { dados = e.data ? e.data.json() : {}; } catch (_) { dados = { data: { texto: e.data && e.data.text() } }; }
  const aviso = avisoDoPush(dados);
  e.waitUntil(self.registration.showNotification(aviso.titulo, {
    body: aviso.texto, icon: './icon-192.png', badge: './icon-192.png', tag: 'farmacia-sngpc', renotify: true
  }));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  e.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((abertas) => {
      const aberta = abertas.find((c) => c.url.startsWith(self.registration.scope));
      return aberta ? aberta.focus() : self.clients.openWindow(self.registration.scope);
    })
  );
});
