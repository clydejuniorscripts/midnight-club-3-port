# Deploying to Cloudflare

The clean, original parts of this project deploy cleanly. **One part is deliberately
left out: publicly hosting the recompiled `game.wasm`.** That file is Rockstar's
code, machine-translated — distributing it to the public is a copyright matter and
your decision to make, not something this guide sets up. Everything *around* it is
here and ready.

## 1. The multiplayer relay → Cloudflare Workers
```
cd relay/cloudflare
npx wrangler login        # your Cloudflare account
npx wrangler deploy
```
Gives `wss://mc3-relay.<your-subdomain>.workers.dev`. To use your domain instead,
uncomment the `routes` block in `wrangler.toml` (`relay.dubedition.xyz/*`). Rooms
are free when idle (WebSocket Hibernation). Point the site/game's relay URL here.

## 2. The site (launcher) → Cloudflare Pages or the tunnel
The menu/launcher (`midnight-club-3-web` repo, `index.html`) is static. Either:
- **Pages:** `npx wrangler pages deploy .` — fast, global, free. Set a password with
  Cloudflare Access if you want the login gate (the aiohttp `server.py` Basic-Auth
  is only for the local/tunnel path).
- **Tunnel:** keep `server.py` behind the existing `dubedition.xyz` tunnel
  (`tunnel-config.yml`). Simpler, but traffic crosses your home connection.

## 3. The game shell → static hosting **with COOP/COEP**
The browser build (`web/`) needs cross-origin isolation for its threads, so it must
be served with:
```
Cross-Origin-Opener-Policy: same-origin
Cross-Origin-Embedder-Policy: require-corp
```
On Cloudflare Pages the included `web/_headers` sets these automatically. The game's
own **data** never ships — the player imports their disc with `disc/` into OPFS
(bring-your-own-disc). The game's **code** (`game.wasm`) is the one piece you decide
about hosting; this repo never commits it (`.gitignore`).

## 4. DNS
Point `play.dubedition.xyz` at the site (Pages or tunnel) and, if used,
`relay.dubedition.xyz` at the Worker route. Cloudflare manages the TLS.

## Summary
| Piece | Deploys how | In this repo | Clean to host? |
|---|---|---|---|
| Relay | `wrangler deploy` | `relay/cloudflare/` | ✅ original |
| Site/launcher | Pages or tunnel | `midnight-club-3-web` | ✅ original |
| Disc importer | part of the shell | `disc/` | ✅ original (no game data) |
| Game shell headers | Pages `_headers` | `web/_headers` | ✅ original |
| **`game.wasm`** | you decide | never committed | ⚠️ your call (recompiled game code) |
