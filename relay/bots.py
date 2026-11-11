"""bots.py -- test players for the MC3 web port's free-roam.

Each bot is an ordinary client of the relay: it joins a room and sends the same 'GHST'
position frames a player's page sends (web/index.html, mc3ghost), about 15 times a
second, while driving real streets near the San Diego spawn point. So one person can check
that "other players" show up -- through the real relay, the real page, the game's minimap
and the cars the engine puts in the world for them -- without a second player.

    python bots.py [--n 3] [--room mc3] [--relay ws://127.0.0.1:8090]

Stops when the file bots.off appears beside this script (tools_bots.sh stop), or on Ctrl+C.
A bot takes a place in the room like a player (the relay allows 8 per room).

Frame (little-endian, 55 bytes): 'GHST', u8 1, u32 id, f32 x, f32 y, f32 z, f32 heading,
10 bytes of name, 2 of country code, 10 of crew name, f32 velocity x, f32 velocity z. heading: the page turns it into the forward row of a car matrix
(cos, sin), and that row points out of the BACK of a car in this game, so a bot sends the
direction opposite to its travel.
"""
import argparse, asyncio, math, os, pathlib, struct, time
import aiohttp

OFF = pathlib.Path(__file__).with_name("bots.off")
SPAWN = (399.3, 0.2, -31.1)                      # Arcade > Cruise, San Diego (measured 2026-11-10)
NAMES = ["BotRico", "BotAngel", "BotVince", "BotOscar", "BotBishop", "BotLeo", "BotSavo"]

FLAGS = ["US", "JM", "JP", "MX", "GB", "BR", "DE"]
CREWS = ["DUB Crew", "DUB Crew", "Luxury", "", "Unbeatable", "", "Luxury"]

# Streets near the spawn, recorded 2026-11-11 from the game's own traffic cars driving their road
# network (each car's rails point, +0xC8; simplified to its corners). x, z in world units; the
# road surface there is at y = 0. A bot drives one to its end and back.
ROUTES = [
    [(381.3, 257.1), (396.3, 257.0), (401.0, 255.5), (408.6, 249.1), (411.9, 242.5), (412.3, 49.4),
     (410.7, 37.3), (407.5, 26.5), (402.6, 15.3), (236.0, -341.8)],
    [(290.2, -1.5), (388.2, -47.2), (392.7, -48.2), (750.3, -48.0)],
    [(358.8, 104.3), (290.7, 104.3), (285.4, 102.9), (282.2, 99.4), (279.2, 75.0), (273.9, 57.6),
     (254.7, 15.7), (227.1, -53.3), (134.6, -250.8)],
]
ROAD_Y = 0.0

def route_at(route, s):
    """Point and travel direction at distance s along route driven there and back."""
    seg = [math.dist(route[i], route[i + 1]) for i in range(len(route) - 1)]
    total = sum(seg)
    s %= 2 * total
    back = s > total
    if back:
        s = 2 * total - s
    for i, L in enumerate(seg):
        if s <= L or i == len(seg) - 1:
            (x0, z0), (x1, z1) = route[i], route[i + 1]
            f = min(1.0, s / L) if L else 0.0
            dx, dz = (x1 - x0) / (L or 1), (z1 - z0) / (L or 1)
            if back:
                dx, dz = -dx, -dz
            return x0 + (x1 - x0) * f, z0 + (z1 - z0) * f, dx, dz
        s -= L

def frame(bot_id, x, y, z, heading, name, cc="", crew="", vx=0.0, vz=0.0):
    # ..., 10 bytes of name, 2 of country (ISO 3166), 10 of crew name, velocity x z (units/s)
    return struct.pack("<4sBIffff10s2s10sff", b"GHST", 1, bot_id, x, y, z, heading,
                       name.encode()[:10], cc.encode()[:2], crew.encode()[:10], vx, vz)

async def bot(session, relay, room, k):
    name = NAMES[k % len(NAMES)]
    bot_id = 0xB0700000 + k
    # each on its own street, at its own speed, starting part of the way along
    route = ROUTES[k % len(ROUTES)]
    speed = 18 + 5 * k                            # world units per second
    s = 60.0 * k
    while not OFF.exists():
        try:
            async with session.ws_connect(f"{relay}/lan?room={room}&name={name}", heartbeat=20) as ws:
                print(f"{name}: in room {room}", flush=True)
                last = time.monotonic()
                while not OFF.exists() and not ws.closed:
                    now = time.monotonic(); dt = now - last; last = now
                    s += speed * dt
                    x, z, vx, vz = route_at(route, s)
                    await ws.send_bytes(frame(bot_id, x, ROAD_Y, z, math.atan2(-vz, -vx), name,
                                              FLAGS[k % len(FLAGS)], CREWS[k % len(CREWS)],
                                              vx * speed, vz * speed))
                    await asyncio.sleep(0.066)
        except Exception as e:                                         # relay restarting, room full, ...
            print(f"{name}: {e!r}; retrying", flush=True)
        await asyncio.sleep(3)

async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--room", default="mc3")
    ap.add_argument("--relay", default="ws://127.0.0.1:8090")
    a = ap.parse_args()
    if OFF.exists():
        OFF.unlink()
    async with aiohttp.ClientSession() as session:
        await asyncio.gather(*(bot(session, a.relay, a.room, k) for k in range(max(1, min(a.n, 6)))))
    print("bots stopped", flush=True)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
