# Vendored ontosphere

- Upstream: https://github.com/ThHanke/ontosphere
- Version: v1.2.0 (tag), source commit `fd522d8`
- License: Apache-2.0 (see `LICENSE` in this directory)
- Acquired: 2026-11-28 via `https://api.github.com/repos/ThHanke/ontosphere/tarball/v1.2.0`
- Tarball SHA-256: `79eb1011ed953d94098b61aab522dd82248a3e0a5ba60c0d96fdafa2f448c29a`
- Contents: production build (`dist/`) generated with upstream `vite build`
  (Node v24.16.0, npm 11.13.0, `npm ci --ignore-scripts` then `npx vite build`).
  The prebuild step `scripts/generate-mcp-json.mjs` fails on Windows ESM
  paths, but the committed `public/.well-known/mcp.json` (32 tools) is
  already up to date and ships inside `dist/`.

## Why vendored

ontosphere is a standalone browser application, not an npm library. The
build output is the only integration surface. The iOnto coupling points
are (a) the RDF projection layer (`ontology_domain/rdf_projection.py`)
and (b) the postMessage MCP protocol — both are frontend-agnostic, so a
future replacement canvas would not touch the Python side.

## Upgrade procedure

1. Download the new tarball from api.github.com, verify SHA-256.
2. `npm ci --ignore-scripts && npx vite build` in the extracted source.
3. Replace `dist/`, update this file.
