# Midnight Club 3: DUB Edition — web port (infrastructure)

The in-browser (WebAssembly) port of **Midnight Club 3: DUB Edition**, built on
[mcdub3-nx](https://github.com/laureladastra/mcdub3-nx) / xboxrecomp. This repo is
the **original port infrastructure** — the browser host, the Emscripten porting
scripts, the disc importer, and the multiplayer relay.

> **No game files and no game-derived code are included.** You bring your own
> legally-owned Xbox disc; the importer reads it into your browser's private
> storage, and the recompilation is done locally from your own copy. The
> recompiled game code (`.wasm`, the lifted C, `web-port.patch`) is never
> committed — see `.gitignore`.

## Layout
- **`disc/`** — bring-your-own-disc importer: parses an Xbox XISO/Redump image
  (XDVDFS) and streams it into the browser's OPFS, validating `default.xbe`.
  Includes a Node verifier.
- **`relay/`** — multiplayer relay: a game-agnostic binary WebSocket forwarder.
  `relay.py` (local/testing) and `cloudflare/` (Workers + Durable Objects).
- **`web/`** — the browser host/shell (page, workers, local server).
- **`nvnet.c`** — NvNet NIC emulation for Xbox System Link in the browser.
- **`*.py` / `*.sh`** — the Emscripten porting + build scripts, applied to a
  fresh mcdub3-nx lift of *your own* disc (`rebuild.sh`).
- **`STATUS.md`** — where the port stands.

## Model
Clean-room, like NFSU2's web port: the tools are public, the game is yours.
Nothing here runs without a disc you supply.

Not affiliated with Rockstar Games or Take-Two. A personal fan/preservation project.
