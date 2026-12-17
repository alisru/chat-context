// Injected into a Google Flow project page BEFORE generating.
// Records the responses of flowMedia:batchGenerateImages so the generated
// images can be harvested afterwards. Pass-through only: it does not alter
// any request, and in particular it does not touch the reCAPTCHA token that
// Flow attaches. Generation is driven by real clicks in the UI.
(() => {
  if (window.__flowgen) { window.__flowgen.reset(); return 'recorder already installed, reset'; }
  const store = { entries: [] };
  store.reset = () => { store.entries.length = 0; return 'reset'; };
  // Results deliberately expose mediaId and count only, never the signed URL.
  // Those URLs carry Expires/Signature query strings which must not be echoed
  // back into an agent transcript; harvest.js consumes them inside the page.
  store.results = () => store.entries.map((e, i) => ({
    i, mediaId: e.mediaId, w: e.w, h: e.h, hasUrl: !!e.url
  }));
  store.errors = [];
  const origFetch = window.fetch;
  window.fetch = async function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || String(input);
    const res = await origFetch.apply(this, arguments);
    if (url.includes('flowMedia:batchGenerateImages')) {
      try {
        const txt = await res.clone().text();
        const j = JSON.parse(txt);
        if (j && j.media) {
          for (const m of j.media) {
            const g = (m.image && m.image.generatedImage) || {};
            const d = (m.image && m.image.dimensions) || {};
            store.entries.push({ mediaId: m.name, url: g.fifeUrl, w: d.width, h: d.height });
          }
        } else if (j && j.error) {
          store.errors.push({ code: j.error.code, status: j.error.status, message: j.error.message });
        }
      } catch (e) { store.errors.push({ code: 'parse', message: String(e && e.message) }); }
    }
    return res;
  };
  window.__flowgen = store;
  return 'recorder installed';
})()
