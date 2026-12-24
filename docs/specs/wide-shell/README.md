# Wide-screen shell preview

Status: the owner approved **Après** for the wide-screen layout issue. It is
implemented in `app.css` (the per-panel height scripts are removed), so Avant and Après now look the same on this
branch; compare against an older build to see Avant.

The real Web UI, with example data and a fake torrent client, plus one stylesheet that holds the proposed layout. A
bar at the top switches **Avant** (today) and **Après** (proposed) and shows the window size, the empty space on the
right, and whether the page and the panel scroll.

```bash
.venv/bin/python docs/specs/wide-shell/serve.py
```

Open http://127.0.0.1:8766/wide-shell-preview/signin: it signs in and opens the page. `?layout=before|after` picks
the layout.
Every connection outside this server is refused; no real client or c411 is reached.

## What Après changes

- **Full width.** `main` loses its 1900 px cap: nothing is left empty on the right at 2560 px.
- **One scroll per page.** `main` is at least one window tall and gives the panel what is left under the header,
  the update notice and the Zen band. The panel scrolls inside; the page itself does not. Pages without a panel
  (Activité) scroll as before.
- **Zen band on the bottom edge**, under the panel instead of over its last lines.
- **Same minimum (240 px) for every panel**, so a short window does not scroll twice.
- Médias fills the window without subtracting the header it hides.

Everything is in `preview.css`. In the app, the same rules would replace the height that each page script computes
(`innerHeight − top − 16…40 px`), which then can be deleted.

## Measured (Avant → Après)

| Window | Pages | Avant | Après |
| --- | --- | --- | --- |
| 2560 × 1440 | all | 470 px empty on the right | 0 px |
| 2560 × 1440 | Paramètres, Documentation | page and panel both scroll | panel only |
| 2560 × 1440 | Recherche, RSS, Bibliothèque, Upload, Zen | page scrolls, band over the panel | nothing extra scrolls, band under the panel |
| 1920 × 1080 | Zen, Paramètres, Documentation | page and panel both scroll | panel only |
| 1280 × 560 | Paramètres | page and panel both scroll | panel only |
| 375 × 812 | Recherche, Zen | page scrolls under the band | panel only |

`screens/` holds the before/after captures (2560 Documentation and Recherche, 1920 Paramètres and Zen).

## Open questions

- At 2560 px long guide lines become hard to read. Should Documentation (and other text pages) cap their text width
  inside the panel, while the shell stays full width?
- Médias has no films in this example data: check the banner and theatre on the owner's library.
- The desktop app already scrolls one area per page (`ownsScrolling`) and is not changed.
