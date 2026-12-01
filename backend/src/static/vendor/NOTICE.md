# Vendored front-end libraries

These files are served from the app itself so that no page loads script or styles from a third
party, the app works offline, and the Content-Security-Policy can restrict scripts to `'self'`.
Each is an unmodified copy of the published file unless its row says otherwise; update by replacing
the file and the reference in `templates/_head_meta.html`.

| Library | Version | File | Source | Licence |
| --- | --- | --- | --- | --- |
| Tailwind CSS (Play CDN build, with the typography plugin 0.5.16) | 3.4.17 | `tailwind/tailwind-3.4.17-typography-0.5.16.js` | `https://cdn.tailwindcss.com/3.4.17?plugins=typography@0.5.16` | MIT |
| Chart.js | 4.6.2 | `chartjs/chart-4.6.2.umd.min.js` | `https://cdn.jsdelivr.net/npm/chart.js@4.6.2/dist/chart.umd.min.js` | MIT |
| chartjs-plugin-datalabels | 2.2.0 | `chartjs/chartjs-plugin-datalabels-2.2.0.min.js` | `https://cdn.jsdelivr.net/npm/chartjs-plugin-datalabels@2.2.0/dist/chartjs-plugin-datalabels.min.js` | MIT |
| htmx | 2.0.4 | `htmx/htmx-2.0.4.min.js` | `https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js` | 0BSD |
| Alpine.js | 3.15.12 | `alpine/alpine-3.15.12.min.js` | `https://unpkg.com/alpinejs@3.15.12/dist/cdn.min.js` | MIT |
| Font Awesome Free (CSS and woff2 fonts) | 6.4.0 | `fontawesome/` | `https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.4.0/` | Icons CC BY 4.0, fonts SIL OFL 1.1, code MIT |

The htmx, Alpine and Font Awesome copies match the integrity hashes the templates previously pinned
for the CDN versions. The mana, keyrune and font directories carry their own notices.

## Card scanner (`collectorvision/`)

The `/scan` page recognises cards in the browser with
[CollectorVision](https://github.com/HanClinto/CollectorVision). These files are **not** loaded by
`_head_meta.html`; the page loads them as a module worker from `/scan/rt/`. Recreate the directory
with `tools/vendor_collectorvision.sh` rather than editing it by hand.

| Library | Version | File | Source | Licence |
| --- | --- | --- | --- | --- |
| CollectorVision web scanner worker | commit `5b562f4ec62f` | `collectorvision/scanner.worker.mjs` | `https://github.com/HanClinto/CollectorVision/blob/5b562f4ec62fed6938891c4f2209426ff5a07c0a/examples/web_scanner/scanner.worker.mjs` | AGPL-3.0 |
| CollectorVision Catalog v2 client | commit `5b562f4ec62f` | `collectorvision/lib/collectorvision-catalog-v2.mjs` | `https://github.com/HanClinto/CollectorVision/blob/5b562f4ec62fed6938891c4f2209426ff5a07c0a/examples/web_scanner/lib/collectorvision-catalog-v2.mjs` | AGPL-3.0 |
| ONNX Runtime Web | 1.24.3 | `collectorvision/vendor/onnxruntime-web/ort.webgpu.min.mjs`, `ort-wasm-simd-threaded.asyncify.mjs` | `https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-1.24.3.tgz` (`package/dist/`) | MIT |

**The two CollectorVision files are modified.** They are Copyright their upstream authors and
licensed under the GNU Affero General Public License v3.0 (`collectorvision/LICENSE`). The changes
made for scryme, on 2026-11-30, are exactly those in `collectorvision/scryme.patch`, and each is
marked with a `// scryme:` comment in the file:

- `scanner.worker.mjs` accepts a `catalogFeedUrl` in its `init` message, so the catalog can be
  loaded from this instance instead of the upstream host.
- `collectorvision-catalog-v2.mjs` accepts catalog file URLs on the page's own origin (relative, and
  over plain http) in addition to absolute https URLs. Size and sha256 verification are unchanged.
  It also verifies sha256 with a JavaScript implementation when `crypto.subtle` is missing, which
  it is outside a secure context (a phone reaching the instance over plain http).
- Upstream's `__BUILD_ID__` placeholder is replaced with the commit id above.

The ONNX Runtime Web files are unmodified.

Three further files are **downloaded at run time** into the data directory rather than committed,
each verified against a sha256 pinned in `src/scanner_assets.py`:

| File | Version | Source | Licence |
| --- | --- | --- | --- |
| Cornelius card-corner detector (`detector.onnx`) | 2.12 | `https://huggingface.co/HanClinto/cornelius` | AGPL-3.0 |
| Milo card embedder (`milo.onnx`) | 1.0.0 | `https://huggingface.co/HanClinto/milo` | AGPL-3.0 |
| ONNX Runtime Web binary (`ort-wasm-simd-threaded.asyncify.wasm`) | 1.24.3 | `https://cdn.jsdelivr.net/npm/onnxruntime-web@1.24.3/dist/` | MIT |

The card catalog the scanner matches against is published by
[CollectorVisionCatalog](https://github.com/HanClinto/CollectorVisionCatalog) (MIT) and mirrored the
same way.
