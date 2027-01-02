# Changelog — Jev MCP

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `mcp-gateway.json` tells a local MCP gateway how to start this server for all clients.

### Changed

- An image path must start with a folder in `JEV_IMAGE_ROOTS`, as written there or as its real location.
  A path that reaches the folder through a link outside of it is now refused. So is one with a
  short name such as `PROGRA~1` for the folder, unless it is written so there, and one with `\\?\` in front.
- HTTP mode on Windows: names in the key file count in any case, as in stdio mode.
- The error for a missing key says where the key can be in HTTP mode.

### Fixed

- HTTP mode: when a client leaves while its request is prepared, the paid call is no longer made.
- HTTP mode: a key file on a slow drive no longer holds up other clients.

### Security

- Image paths on the network and device paths are refused before anything opens them, also as folders in
  `JEV_IMAGE_ROOTS` and as targets of links. Opening one could show the Windows sign-in to a foreign server.
- A missing and a forbidden image file give the same error.
- Wrongly typed `images` entries get one short error. Before, 1.2 MiB of them took 145 MiB of memory and
  gave an answer of 17 MB.

## [0.6.1] — 2026-12-25

### Changed

- The icon in the server info is the new balance mark, drawn sharp for small sizes.

## [0.6.0] — 2026-12-23

### Changed

- A failed tool call now has `isError: true` in the MCP result. Its text and its `ok`/`error` envelope are the
  same as before.
- The icon is part of the source code, so a package without the image file no longer stops the start.

## [0.5.1] — 2026-12-23

### Fixed

- HTTP mode on Windows: when the server cannot accept connections at all, it now waits between tries
  and logs the reason.

## [0.5.0] — 2026-12-23

### Added

- The server returns its icon in the server info (`icons`, MCP specification 2025-11-25), so clients can
  show it.

## [0.4.1] — 2026-12-23

### Fixed

- HTTP mode on Windows: connections that were reset at once closed the port of the server, and nobody
  could connect until a restart. The server now goes on listening.

### Changed

- Needs uvicorn 0.36 or later.

## [0.4.0] — 2026-12-23

### Added

- HTTP mode (`JEV_MCP_TRANSPORT=http`): one process on `127.0.0.1` serves many local clients. It needs
  a bearer, checks `Host` and `Origin`, and keeps nothing between calls. stdio stays the default.
- In HTTP mode the API key file is read for each call, and no `.env` file is taken from the working
  directory or the project folder.

### Changed

- Images are read and checked in a worker thread, so they do not hold up other calls.

### Fixed

- A `.env` file that starts with a byte order mark no longer loses its first key.

### Removed

- `engineering/`: the jev-engineering decision layer and permission gate now live in their own
  private repository. This copy was a stale snapshot and was never released.

## [0.3.0] — 2026-10-16

### Added

- Experimental image assets across all judgment tools: base64 PNG/JPEG or absolute local paths,
  explicit `allow_images`, nested and embedded references, full decoding and bounded multipart uploads.
- `jev_box` and batch `type: box` with validated normalized coordinates and nullable confidence.
  Raw Box answers remain available; optional targets use application-level Noul presence gates.
- Per-request `long_context` opt-in with a larger bounded text budget and documented TypeSafe header.
- Optional vision/evaluation dependencies and `vision prepare|run|evaluate`: EXIF/RGB preparation,
  hashes and coordinate transforms, resolution/compression variants, tiles, offline overlays/plots,
  frozen group manifests, annotation isolation, bounded live runs, fingerprints and safe resume.
- Calibration, classification, Score, presence-gated localization, coverage-risk, latency,
  token and recorded-price cost metrics, plus six runnable synthetic task examples.

### Changed

- **Model-default migration:** the default is now `jev-1.14.0`. Set `JEV_MODEL=jev-1.13.0`
  or pass `model` per request to retain the prior model. Experimental features remain opt-in.
- Require `typesafe-sdk>=0.7.5,<1`; local image files additionally require `JEV_IMAGE_ROOTS`.
- Update API contracts and the canonical Jev decision skill; regenerate Cursor and Codex mirrors.

### Fixed

- Restore canonical safety metadata and valid relative links in 25 framework workflow skills,
  resolving the frontmatter release gate without weakening validation.

## [0.2.0] — 2026-09-22

### Added

- Stdio MCP tools for TypeSafe System One: `jev_choice`, `jev_score`, `jev_noul`, and `jev_system_one`.
- `jev-mcp` CLI / `scripts/run_jev_mcp.py` launcher with `JEV_TOKEN` (or `TYPESAFE_API_KEY`) auth and pinned default model `jev-1.13.0`.
- Project MCP config entry `jev-rw-systemone` and mocked unit tests for credentials, normalize, and tools.
- Project seeded from synthet-code-framework.

