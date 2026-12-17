// Run in the Flow project page AFTER generation has completed.
// Fetches each generated image from the CDN inside the page (the signed
// fifeUrl is CORS-enabled from the labs.google origin), wraps it in a
// same-origin blob URL, and triggers a normal Chrome download for each.
//
// Doing the fetch in-page keeps the signed URL out of the agent transcript:
// only filenames and mediaIds ever come back. Chrome's configured download
// directory receives the files; collect.sh then moves them into generated/.
//
// Set window.__FLOWGEN_PREFIX before calling to control filenames.
await (async () => {
  const s = window.__flowgen;
  if (!s) return 'ERROR: recorder not installed';
  if (s.errors.length) return 'ERROR from Flow: ' + JSON.stringify(s.errors);
  if (!s.entries.length) return 'ERROR: no generated images captured';
  const prefix = window.__FLOWGEN_PREFIX || 'flowgen';
  const saved = [];
  for (let i = 0; i < s.entries.length; i++) {
    const e = s.entries[i];
    if (!e.url) { saved.push({ i, error: 'no url' }); continue; }
    try {
      const blob = await (await fetch(e.url)).blob();
      const ext = (blob.type && blob.type.split('/')[1]) || 'jpg';
      const name = prefix + '-' + String(i + 1).padStart(2, '0') + '.' + (ext === 'jpeg' ? 'jpg' : ext);
      const burl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = burl; a.download = name;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(burl), 60000);
      saved.push({ i, name, bytes: blob.size, dims: e.w + 'x' + e.h });
      await new Promise(r => setTimeout(r, 300));
    } catch (err) {
      saved.push({ i, error: String(err && err.message) });
    }
  }
  return JSON.stringify(saved, null, 1);
})()
