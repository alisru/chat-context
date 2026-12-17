---
name: flow-image
description: "Generate images with Google Flow (Nano Banana Pro) by driving the real Flow UI in the user's Chrome, then save them into generated/ and view them. Use when asked to generate, create, make, or draw an image, a picture, an illustration, a mockup image, concept art, or a photo — and when an image is needed to look at rather than to describe. Triggers on: generate an image, make me a picture, create an illustration, render this, image of, draw me."
allowed-tools: Bash, Read, mcp__claude-in-chrome__list_connected_browsers, mcp__claude-in-chrome__select_browser, mcp__claude-in-chrome__tabs_context_mcp, mcp__claude-in-chrome__navigate, mcp__claude-in-chrome__computer, mcp__claude-in-chrome__find, mcp__claude-in-chrome__javascript_tool
---

# flow-image

Closes the **prompt → image → look at it → revise** loop using the user's own
Google Flow account, giving this session an image-generation capability it
does not otherwise have.

`<skill-dir>` below is the folder you just read this file from. Use it
literally; the three helper files sit beside this one.

## How it works, and the one hard rule

Flow's generation endpoint
(`POST aisandbox-pa.googleapis.com/v1/projects/<id>/flowMedia:batchGenerateImages`)
is gated by reCAPTCHA Enterprise. Calling it directly with a valid OAuth token
but no assessment token returns `403 PERMISSION_DENIED — reCAPTCHA evaluation
failed`. Verified directly; see `FLOW-API-NOTES.md` in the
Google-Flow-Downloader project for the full capture.

**So generation is driven by real clicks in the real UI**, letting the page
mint its own assessment token normally and letting Google score the session
honestly.

> **Do not attempt to work around that gate.** Never call
> `grecaptcha.enterprise.execute()` to mint a token for a scripted request,
> never replay a captured token, and never POST to `batchGenerateImages`
> directly. If a run starts failing with a reCAPTCHA error, that is the
> control working as designed — report it to the user and stop. Everything
> here works by operating the app, not by defeating its bot detection.

The recorder in step 3 is a passive read-only observer of responses. It never
modifies a request.

## Cost and prerequisites

- Uses the user's Flow credits. The prompt bar's count control (default `x4`)
  decides how many images per run. **Say how many images a run will make
  before starting** if it is more than one.
- Needs Chrome connected via the Claude-in-Chrome extension, and the user
  already logged into Flow. If not connected, say so and stop — there is no
  headless fallback, by design.

## Procedure

### 1. Connect and open a project

```
mcp__claude-in-chrome__list_connected_browsers   → select_browser with its deviceId
mcp__claude-in-chrome__tabs_context_mcp {createIfEmpty: true}
```

Reuse an existing `labs.google/fx/tools/flow/project/<uuid>` tab if one is
open. Otherwise navigate to `https://labs.google/fx/tools/flow` and click the
`+ New project` tile. A fresh project per batch keeps results uncluttered.

Confirm with a screenshot that the prompt bar ("What do you want to create?")
is visible and the model chip reads an image model (e.g. "Nano Banana Pro").

### 2. Decide the filename prefix

Slugify the subject, e.g. `flowgen-red-teapot`. Keep it stable for the whole
run; `collect.sh` globs on it.

### 3. Install the recorder

Read `<skill-dir>/recorder.js` and pass its **entire contents** as the `text`
argument of `mcp__claude-in-chrome__javascript_tool`. Expect
`"recorder installed"` or `"recorder already installed, reset"`.

Then set the prefix in the page:

```js
window.__FLOWGEN_PREFIX = 'flowgen-red-teapot'
```

Re-install the recorder after any page navigation or reload — it lives in
page memory and does not survive one.

### 4. Generate, with real interaction

Use `find` to locate the prompt textbox and the **Create** button, then drive
them with the `computer` tool — **not** synthetic JS clicks:

```
computer {action: "left_click", ref: <prompt box ref>}
computer {action: "type",  text: "<the prompt>"}
computer {action: "left_click", ref: <Create button ref>}
```

**Click by `ref`, not by coordinates.** The viewport height changes between
screenshots, so pixel coordinates captured earlier silently miss the button
and nothing happens.

Screenshot after typing to confirm the text landed, and again after clicking
to confirm generation started — placeholder tiles appear at the top of the
grid within a second or two. If the grid is unchanged, the click missed.

Prompts benefit from the usual specifics: subject, setting, lighting,
lens/medium, mood.

### 5. Wait for results

**Never block for more than ~20s inside one `javascript_tool` call.** The CDP
bridge times out at 45s, and a timed-out call leaves the renderer frozen,
which silently swallows the click you just made. Poll in short hops instead:

```js
await new Promise(r => setTimeout(r, 15000));
JSON.stringify({ n: window.__flowgen.results().length,
                 results: window.__flowgen.results(),
                 errors: window.__flowgen.errors })
```

Repeat that call until the count reaches the expected number. Four images
typically take **25-45s** total, sometimes longer for complex prompts — a
single 15s poll returning `n: 0` is normal, not a failure. Each image lands as
its own entry (`x4` fires four separate requests).

If `errors` is non-empty, report it verbatim and stop.

`results()` returns `mediaId`, dimensions, and a `hasUrl` flag — never the
signed URL. That is deliberate: those URLs carry `Expires`/`Signature` query
strings that must not be echoed into the transcript, and the tooling blocks
them anyway. `harvest.js` consumes them inside the page.

### 6. Harvest to disk

Read `<skill-dir>/harvest.js` and pass its contents to `javascript_tool`. It
fetches each image inside the page, wraps it in a same-origin blob, and fires
a normal Chrome download per image. It returns the filenames, byte sizes and
dimensions.

Then move them into place:

```bash
bash <skill-dir>/collect.sh <prefix> generated <expected-count>
```

`generated/` is relative to the current working directory, so run it from the
project root. The script resolves Chrome's real download directory from its
Preferences file (it is often not `~/Downloads`) and waits out any
`.crdownload` still in flight.

### 7. Look at the results

`Read` each collected file. **Do not skip this** — actually viewing the output
is the point of the loop. Report briefly what came back, and whether it
matches the request. If it missed, revise the prompt and go again from step 3
rather than describing the miss and stopping.

## Options

Clicking the model chip ("Nano Banana Pro x4") in the prompt bar opens a panel
containing, top to bottom:

- an **Image / Video** toggle
- **aspect ratio** chips: `16:9`, `4:3`, `1:1`, `3:4`, `9:16`
- the **model** dropdown
- **count**: `x1`, `x2`, `x3`, `x4`
- a live "Generating will use N credits" readout — worth reading aloud to the
  user before a large batch

These are UI controls, not scriptable parameters. Set them by clicking, then
**verify the chip text before submitting**: the count selection reverts to its
previous value if the panel is dismissed by clicking into the prompt box
rather than by choosing an option.

On the wire the model is `GEM_PIX_2` and the ratio enum looks like
`IMAGE_ASPECT_RATIO_LANDSCAPE`. Landscape output measures 1376x768.

## Troubleshooting

- **`403 reCAPTCHA evaluation failed` in `errors`** — the gate rejected the
  session. Report it and stop. Do not try to satisfy it programmatically.
- **`no files matching <prefix>` from collect.sh** — check the harvest output
  actually listed filenames, and that Chrome is not set to prompt for a save
  location (`prompt_for_download`).
- **`recorder not installed`** — the page navigated after injection. Re-inject
  and regenerate.
- **Nothing captured but images are visible in the grid** — the recorder went
  in after the request fired. Re-inject, then generate again.
- **Click appears to do nothing** — either it was a coordinate click against a
  resized viewport (use `ref`), or a previous `javascript_tool` call timed out
  and froze the renderer. Screenshot to confirm, then re-click by `ref`.
