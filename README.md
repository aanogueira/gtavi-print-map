# GTA VI all-points print map

Python scripts for creating a large, tiled print of the current GTA VI map and its point-of-interest data. The scripts and this README are the project source; generated previews, caches and print files live in Git-ignored `outputs/` and are not uploaded to GitHub.

## Print design

- Day map, zoom 14, crop **10,976 × 12,944 px**.
- **36 A4 portrait pages**, arranged as 6 columns by 6 rows (A–F, 1–6). Trimmed map size: about **115 × 167.2 cm**.
- **5 mm** white page margins, **10 mm** repeated image overlap, and **242.43 native-resolution DPI**.
- Includes the ordinary map markers and region labels: the current build has **18,983 markers**, **614 categories**, **21 visual groups** (including hidden/spoiler groups), and **96 region labels**. Counts can change as live source data changes.
- Markers use colors and geometric shapes, not the website's original pictograms. Coincident markers are not displaced. Wildlife distribution samples are excluded.
- Any overview illustration is basemap-only; it is not a demonstration of the printed points.

## Repository layout

```text
scripts/             Eight standalone Python scripts
outputs/preview/     Generated preview and zoom-11 base tiles (Git-ignored)
outputs/print/       Generated print files, caches and proofs (Git-ignored)
```

## Requirements

- **uv** is the only tool you need to install. Each script declares its Python dependencies with PEP 723 metadata. `uv run` resolves them automatically and uses **Python 3.11 or newer**; no manual `pip` or virtual-environment setup is needed.
- The full build needs network access to the public sources below. Allow several hundred MB of local disk space and about **1 GB of working memory** for the full-resolution export.
- The exporter prefers Arial and falls back to Helvetica. Font substitution for English and Portuguese text on other operating systems has not been verified.

Run commands from the repository root. Paths are resolved from each script's location, so a script can also be run from any working directory by passing its absolute path, for example `uv run /absolute/path/to/repository/scripts/gtavi-print-preview.py`.

## Build the final print set

Run these commands **in order** from the repository root:

```sh
uv run scripts/gtavi-print-preview.py
uv run scripts/gtavi-resolution-check.py
uv run scripts/gtavi-print-export.py
uv run scripts/gtavi-guide-pt.py
uv run scripts/gtavi-gift-guide-pt.py
```

1. `gtavi-print-preview.py` builds the zoom-11 base64 tiles required by the other scripts.
2. `gtavi-resolution-check.py` creates a 1024 × 1024 zoom-14 city reference used by the exporter's pixel check.
3. `gtavi-print-export.py` downloads the roughly 187 MB `day_v4.pmtiles` archive to `outputs/print/day_v4.pmtiles`, reads live POI data, and extracts 2,288 zoom-14 tiles (about 142 megapixels / 430 MB of RGB raster data). It creates the 36-page map PDF, the English technical guide, a sample PNG, metadata and a native-resolution JPG.
4. `gtavi-guide-pt.py` creates the Portuguese technical guide from cached local material; it does not fetch source data over HTTP.
5. `gtavi-gift-guide-pt.py` creates the Portuguese recipient's assembly guide from cached local material; it does not fetch source data over HTTP.

### Optional historical proofs

These earlier proof layouts are independent extras, not part of the final print build:

```sh
uv run scripts/gtavi-portrait-proof.py
uv run scripts/gtavi-labelled-proof.py
uv run scripts/gtavi-all-points-proof.py
```

They generate, respectively, a 9-sheet portrait crop proof, a 16-sheet proof of four selected categories (110 markers), and a 16-sheet all-points proof.

## Generated print files

The final PDFs are written under `outputs/print/`:

- `gtavi-day-all-points-36-a4.pdf`: 36 A4 portrait map sheets.
- `guia-de-montagem-pt-PT.pdf`: two-page recipient's guide in European Portuguese, written directly to the recipient (`tu`, with instructions such as “Organiza” and “Recorta”).
- `gtavi-printing-guide.pdf`: two-page English technical guide.
- `gtavi-printing-guide-pt-PT.pdf`: two-page European Portuguese technical guide.

For the gift set, print the 36 map sheets plus the two-page recipient's guide: **38 single-sided sheets**. Print A4 portrait at **Actual Size / 100%**. Disable fit-to-page, shrink-to-fit, duplex, and multiple pages per sheet. Print and inspect one sheet first: some printers have larger non-printable margins and may clip the artwork. The 100 mm calibration line is in the technical guides, not the recipient's guide.

For assembly, pencil each sheet's row (A–F) and column (1–6) on its back before trimming. Trim the white borders, overlap the repeated image by 10 mm, align roads and coastline, and assemble the six rows in order. The recipient's guide covers the same process.

## Rebuilds and checks

- A fresh clone will not contain `outputs/`; run the five commands above to regenerate the final set. Generated files remain ignored by Git.
- Scripts overwrite the outputs they own. The PMTiles download is cached at `outputs/print/day_v4.pmtiles`, but a cached archive does not imply that raster extraction or export will be skipped on a later run.
- Built-in checks cover source headers and bounds, the exact city-patch reference, A4 page count and overlap, all-point region coverage, and unchanged Portuguese guide references. Native DPI is measured from the raster and print dimensions; these checks do not establish official GTA VI map accuracy.

## Sources and attribution

- [Jean Ropke's GTA VI map](https://jeanropke.github.io/GTAVIMap/)
- [Map datasets](https://jeanropke.github.io/GTAVIMap/data/datasets.json), [region data](https://jeanropke.github.io/GTAVIMap/data/gtavi/regions.json), and [English locale](https://jeanropke.github.io/GTAVIMap/locales/en.json)
- [Day map tiles](https://map-tiles.b-cdn.net/assets/gtavi/day_v4.pmtiles)

Map and game assets belong to Jean Ropke, Rockstar Games, and their respective rights holders. This repository contains our export scripts and documentation, not copied web-app code, and does not grant permission to redistribute map imagery or game assets. Respect the source and rights holders' terms when generating or sharing outputs.
