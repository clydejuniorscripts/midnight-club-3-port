#!/usr/bin/env python3
"""Dev server for the WebAssembly build.

  /              web/index.html
  /mcdub3.js     the build (work-dub/build-web), .wasm beside it
  /disc/<name>   the disc importer (web/disc: disc-import.js worker, disc-core.js)
  /game/<path>   your extracted disc, with Range support, to this computer only
                 (the page uses it with no picker when opened on localhost)
  /dev/disc.iso  development, with --dev-iso <file>: a disc image for testing
                 the importer end to end (the page's ?DEVISO=1)

Every response is cross-origin isolated (COOP/COEP), which SharedArrayBuffer
and so the game's threads need.
"""
import argparse, pathlib, mimetypes
from aiohttp import web

# The multiplayer relay is a separate, hostable service (relay/relay.py, the
# NFSU2 session's build): WS /lan?room=<id> forwards frames between players.
# Run it with `python relay/relay.py --port 8090`. The page connects there.

ap = argparse.ArgumentParser()
ap.add_argument("--repo", default=str(pathlib.Path.home() / "mc3-web"))
ap.add_argument("--port", type=int, default=8099)
ap.add_argument("--dev-iso", default=None)
a = ap.parse_args()
repo = pathlib.Path(a.repo)
build = repo / "work-dub" / "build-web"
game = (repo / "game").resolve()
mimetypes.add_type("application/wasm", ".wasm")

@web.middleware
async def isolate(request, handler):
    resp = await handler(request)
    print(request.method, request.path_qs, request.headers.get("Range", ""), resp.status, flush=True)
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    resp.headers["Cache-Control"] = "no-cache"
    return resp

async def index(request):
    return web.FileResponse(repo / "web" / "index.html")

async def build_file(request):
    name = request.match_info["name"]
    p = build / name
    if not p.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(p)

LOCAL = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}

def local_only(request):
    """The disc's bytes go only to this computer: the server never hands the
    game's data to anyone else, on the network or the internet."""
    if request.remote not in LOCAL:
        raise web.HTTPForbidden(text="The game's files are served only to this computer.")

async def game_file(request):
    local_only(request)
    rel = request.match_info["path"].lstrip("/")      # WasmFS asks for game//<path>
    p = (game / rel).resolve()
    if game not in p.parents or not p.is_file():
        raise web.HTTPNotFound()
    resp = web.FileResponse(p, chunk_size=1 << 20)
    resp.headers["Accept-Ranges"] = "bytes"
    return resp

async def disc_file(request):
    name = request.match_info["name"]
    p = repo / "web" / "disc" / name
    if not p.is_file():
        raise web.HTTPNotFound()
    resp = web.FileResponse(p)
    resp.content_type = "text/javascript"
    return resp

async def dev_iso(request):
    local_only(request)
    if not a.dev_iso or not pathlib.Path(a.dev_iso).is_file():
        raise web.HTTPNotFound()
    resp = web.FileResponse(a.dev_iso, chunk_size=1 << 20)
    resp.headers["Accept-Ranges"] = "bytes"
    return resp

app = web.Application(middlewares=[isolate])
app.router.add_get("/", index)
app.router.add_get("/disc/{name:[a-z-]+\\.js}", disc_file)
app.router.add_get("/dev/disc.iso", dev_iso)
app.router.add_route("*", "/game/{path:.+}", game_file)
app.router.add_get("/{name:mcdub3\\.(js|wasm)}", build_file)
print(f"serving http://localhost:{a.port}/  (game: {game})", flush=True)
web.run_app(app, port=a.port, print=None)
