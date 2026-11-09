# MC3 in the browser: where it stands (2026-11-09)

## Works, in Chrome, from your own Xbox USA disc
- **The lift:** the game's code, lifted to C (21,702 functions) with mcdub3-nx and compiled to WebAssembly (`mcdub3.wasm`, about 54 MB).
- **Intro movies:** Rockstar logo, Rockstar San Diego logo, then the MC3 intro (Start skips it). Movies decode through a Bink-only FFmpeg (LGPL).
- **Front end:** the "Press Start" title screen, the profile screen and name entry, the main menu (Career / Arcade / Networking / Race Editor / Options), and the System Link menus and lobby.
- **Racing:** Career mode, from buying the first car through the career tutorial to the first San Diego race ("Rites of Passage"). Gas, steering, the race clock, the HUD and the minimap all work.
  - **Speed:** **30 frames per second** (the game's own cap) in most of the race with texture merging, per-slot combiner constants and batched uploads; the heaviest moments (1,300+ draws) can dip to about 27 (23–24 before this work), and about 25 on the menus, with the app in front on this laptop's Intel GPU. With another window in front it drops to about 8 (see "Measuring" below).
  - **Stability:** ran for more than 3 minutes of racing without a stall after the fixes below.
- **Sound:** music, effects and movie sound. The APU's output goes into a ring in shared memory, and an AudioWorklet on the page plays it at 48 kHz, about 120 ms behind. The AudioContext starts on the Play click; the browser allows sound only after a user gesture.
  - Code: `audio_fix.py` plus the worklet in `web/index.html`.
  - `?RECOMP_AUDIO=0` turns sound off.
- **Keyboard (PC):** the streaming site's layout:
  - Driving: W gas (Enter too), S brake, A/D steer.
  - Buttons: Space = A (handbrake), C = Y (camera), B = B, Q/E = White/Black, R = radio.
  - System: P = Start, Backspace = Back, arrows = d-pad for menus.
  - A rebinding saved under `localStorage` `mc3.keys` is honoured when served from the same origin.
  - The keys make an Xbox pad in the page, combined with any controller on port 1.
- **Controllers:** hooked up through the Gamepad API (standard layout; LB/RB = White/Black). Not yet tested with a real pad.
- **Saves:** go to the browser's private storage (OPFS) under `/game/UDATA`. A profile and a bought car survive a page reload.
- **Rendering:** WebGL 2 on its own thread, through the toolkit's GLES path.

## Fixed while getting a race running
- **GL queue counters wrapped at 4 GB:** the counters were `size_t`, which is 32-bit in wasm. After about 4 GB of GL commands (a couple of minutes of play) the 48 MB ring's read and write positions disagreed: the GL thread read garbage (out-of-bounds traps) or waited forever (frozen race). Now 64-bit (`queue_fix.py`).
- **Buffer mapping:** Emscripten's `glMapBufferRange` refuses `MAP_UNSYNCHRONIZED` and requires an `INVALIDATE` flag, so it returned NULL and the renderer wrote through NULL. On the web it now maps with `INVALIDATE_RANGE` (`map_fix.py`, `map_fix2.py`), so mapped streaming and draw merging work.
- **Debug aids:**
  - `web/pre.js` prints the stack of errors inside workers.
  - `Module._web_gl_state()` and `Module._web_snapshot()` (from the page's console) dump the GL queue and the title's main thread.
  - `WEB_GL_DEBUG=1` at build time compiles the renderer without inlining (`noinline.py`).

## Fixed earlier
- **Bad bytes from the file layer:** Emscripten's WasmFS fetch backend returned zeros past 1 MB for files of 2 MB or less (its "whole-file" shortcut). The Bink decoder failed on them, and the game then looped on a null callback. Patched to always use the ranged path (`fetchfs_fix.py`, applied to `~/emsdk/.../libwasmfs_fetch.js`).
- **Save folders:** the Xbox hard-disk folders (TDATA / UDATA / CACHE) are now writable mounts. They were read-only before, so the game exited when it tried to create its save metadata.

## Not done
- **Speed work so far:**
  - **Emscripten assertions off** in normal builds (`perf_flags.py`; `WEB_DEBUG=1` at build time brings them back). Menus went from 16 to 25 fps.
  - **Vblank catch-up** (`vblank_fix.py`, `RECOMP_VBLANK_CATCHUP`, web default 4 periods). The game paces itself to the Xbox's 60 Hz vblank, but vblanks that arrived while the timer thread waited for the guest lock were dropped: 42–53/s instead of 60, which capped races near 21 fps. Now 59.8–60/s.
  - **Guest lock handed over by priority** (`RECOMP_GIL_EAGER=1`, web default). The main thread's lock wait fell from about 20% to 5–15%.
  - **Streaming rings** write into a CPU shadow and upload with `glBufferSubData` (`ring_shadow.py`), instead of Emscripten's per-map JavaScript allocation.
  - **Uniform-buffer constants** (`RECOMP_GL_CUBO=1`): first measured at 8 fps, but that run was in the background. In front it gives 24–26 fps, at least as fast as the default (see the table below).
  - **Measure only with the pane visible.** A hidden pane throttles WebGL; GL time per frame goes over a second. Check `document.hidden` and the pane before and after each benchmark.
  - **GL loop from a 1 ms timer** (`glloop_fix.py`, now the default; `WEB_GL_LOOP=raf` brings back the old loop). A frame is shown when it is done, instead of waiting for the next 60 Hz refresh. Races went from 19.8 to 23–24 fps.
  - **One `glUniform4fv` per changed constant span** (`const_span.py`). Uniform time fell from about 12.5 to 7.7 ms per frame at about 1,200 draws; 23 fps.
  - **Tried and rejected:**
    - A MessageChannel GL loop (`glport_fix.py`, `WEB_GL_LOOP=port`): 12–16 fps, so it is opt-in only.
    - Spin-before-sleep (`spin_fix.py`, `RECOMP_SPIN_US`): off by default.
  - **Measuring needs the right machine state.** On this laptop (i7-13700HX, RTX 4070 plus Intel UHD):
    - The Claude app's browser renders on the **Intel UHD**, even when asked for high performance: `ANGLE (Intel ... UHD Graphics ... D3D11)`.
    - When another window is in front (Unity, here), Windows runs the app as background work on efficiency cores. The same race then drops to 8 fps, with each GL call blocking (uniforms 56–61 ms per frame), while the iGPU sits at about 27%.
    - The 23–24 fps figures came from runs where the app had focus. Real players have the game window in front.
    - For fair numbers: put the app (or Chrome) in front, and set it to the RTX 4070 in Windows Settings > System > Display > Graphics.
  - **Foreground re-tests** (Claude window in front, pane visible; `bench.js` drives the race and checks `document.hasFocus()`):

    | Setting | Race fps | Notes |
    |---|---|---|
    | Default (timer loop) | 23.4 / 24.8 | GL thread 0% idle |
    | `RECOMP_GL_FXAA=0&RECOMP_GL_SHARPEN=0` | about the same | post passes are not the cost |
    | `RECOMP_GL_CUBO=1` (constants in a uniform buffer) | 24.2 / 26.4 | the earlier "8 fps" was a background run |
    | `WEB_GL_LOOP=port` | 15.2 | really worse |
    | Light scene (race over, about 420 draws) | 30.0 | the game's own cap |

  - **What holds races at 24–26:**
    - The game waits in D3D `Present` (guest code at `0x003DF62F`, `KeWaitForSingleObject` on the device's flip event) for about 24 ms per frame. A flip completes only when the emulated GPU has finished the frame.
    - The GL thread is busy the whole time, and its calls are slow because Chrome's GPU process is CPU-bound. It uses about 1.6 cores, while the Intel GPU is only 16% busy.
    - Faster calls only make each call slower (the port loop), so the way forward is less work per frame in the GPU process: fewer draws, fewer uniform and texture changes.
  - **Texture merging** (`texmerge.py`, on by default on the web; `?RECOMP_GL_TEXMERGE=0` turns it off; `Module._web_gl_texmerge(0|1)` switches it while running):
    - Draws that differ from the held one only in their textures now join the same GL call. A call carries up to 4 texture sets: set k's stage i is on texture unit 4k+i. Each draw in the call has a set index (`u_dslot`), which the vertex shader passes to the pixel shader.
    - The pixel shader takes texture gradients before choosing the set (`textureGrad`), so mipmaps stay correct where neighbouring pixels belong to different draws.
    - While a call is held, a new draw's texture binds are held back, because binding would end the call. If the draw doesn't join, they are bound normally after the held call goes out.
    - The extra texture units are cleared whenever the draw target changes, so WebGL never sees a texture that is also being drawn into.
    - Programs with dependent texture reads (modes 15/16), and programs on ANGLE's fallback shader without per-draw data, don't use it.
    - **Result**, A/B on the same race (alternating every 12 s, window in front):

      | Texture merging | fps (heavy scenes, about 1,000–1,500 draws) |
      |---|---|
      | On | 29.0, 28.8, 30.0, 26.8 (about 28.7 average) |
      | Off | 25.4, 24.6, 24.0, 21.6 (about 23.9 average) |

      About 230–545 draws per frame now join by texture (in the garage, 352). GL calls fall by 30–40%. Rendering checked in the garage, the tutorial and a 2.5-minute race: no GL or console errors.
  - **Combiner constants per slot** (`cslot.py`): a slot is now textures plus the pixel combiner constants `c0`/`c1`.
    - The pixel shader reads `u_c0[NV_C+i]`, where `NV_C` = slot × 8, from arrays of 32. A merged call that uses slots uploads every slot's rows, then puts the latest draw's back in slot 0.
    - Rows a program's combiners never read (beyond its stage count, or all but row 0 without per-stage constants) no longer count as a change.
    - **Result**, A/B on one race, with Unity busy in the background (about 3 cores), so the absolute numbers are low:

      | Merging | fps rounds | Average |
      |---|---|---|
      | On | 22.6, 27.2, 30.0, 22.4 | 25.6 |
      | Off | 19.8, 14.6, 20.8, 16.4 | 17.9 |

      That is +43%, against +20% with textures alone. The "tex+uni(c0,c1)" census entry is gone, and GL calls are 520–690 per frame against 900–1,090 with merging off.
    - **GPU cost:** the browser's share of the Intel GPU rose to about 42% (16% before the texture work), from explicit-gradient sampling and the per-slot constant lookup. Not the limit on this laptop yet.
  - **Batched vertex/index uploads** (`ringbatch.py`; `Module._web_gl_ringbatch(0|1)` switches it while running):
    - `ring_done` now widens one pending range while allocations follow each other, instead of calling `glBufferSubData` per game draw.
    - The range is uploaded before each draw from the rings (`SGN_DRAW`), before the ring wraps (orphan), and when an allocation doesn't follow on.
    - About 10% less vertex-upload time (2.8–2.9 against 3.1–3.3 ms per frame at about 1,030 draws). No fps difference at the cap.
  - **Measured at the race start line** (car standing, about 1,050 draws per frame, 4 alternating rounds):

    | Texture merging (with `c0`/`c1`) | fps | GL calls |
    |---|---|---|
    | On | 30, 30, 26.8, 30 | about 600 |
    | Off | 24.4, 24.4, 24.0, 22.0 | about 900 |

    Lighter stretches (500–1,000 draws) hold 30 with every switch on. The heaviest moments (1,300–1,500 draws, when the opponents pull away) can still dip.
  - **Next levers:**
    - Draws that change program as well as texture (about 80–90 per frame).
    - Draws with new vertex-program constants and attributes (about 60 per frame).
    - Re-measure the absolute fps with Unity closed.
- **Why races sit at about 20 fps:** the GL thread does about 34 ms of work per race frame (1,300 draws: uniforms 12, draw calls 7, vertices 6, textures 4, programs 3, state 2). The queue is drained once per `requestAnimationFrame` (60 Hz), so a frame that takes over 33 ms waits for the refresh after next: 50 ms, 20 fps. For 30 fps the GL work has to drop under about 30 ms reliably. Options:
  - Fewer `glUniform*` calls per draw (batch the uniforms that change together).
  - More draw merging (13% of draws fold today).
  - Skip unchanged state.
  - Eventually a WebGPU renderer (as nfsu2.xyz uses).
  - Done: the timer loop (refresh rounding gone) and per-span constants. What is left is mostly per-call cost in Chrome's GPU process: textures, vertices and draw calls.
- **4 GB memory:** the layout needs the full 4 GB address space. After many reloads in one browser process the page can fail with "cannot grow the memory to 4 GB"; a new tab fixes it. A compact layout that remaps the high guest regions would cut this to about 400 MB.
- **Menu key repeat:** the menus repeat a held direction after about 90 ms, so a normal key press can move two items. Check the game's repeat timing against the guest clock.
- **Not tried:** Arcade mode, other cities.
- **Online:** the System Link lobby says "network cable is not connected" (`RECOMP_NET_LINK=0`). Online needs the relay from PORT_PLAN.md section 4.
- **Sound latency:** about 120 ms. It could be lowered with `RECOMP_AUDIO_BLOCKS` and a smaller ring.
- **Keyboard rebinding:** no screen for it on this page yet.
- **Code size:** the tiled-aperture fold in every memory access added about 20 MB of wasm. It could be limited to the functions that touch the tiled range.
- **Hidden tab:** the game pauses (no requestAnimationFrame). An optional timer-driven GL loop would keep it running.
- **Site features still to do:** a settings UI (PORT_PLAN.md section 9). Online play: the transport is done (see "Play together" below); the game-side netcode is next.

## Your own disc (done)
- **On this computer (localhost):** the page uses the server's extracted disc directly, with no picker (or an imported copy, if there is one). The server answers `/game/...` and `/dev/disc.iso` only to this computer: from a network address they return 403 (checked: localhost 200, the WSL network address 403). The game's files are never served to other players. On any other origin, players import their own disc.
- **What a public site would host:** the page and the build, about 54.7 MB (`mcdub3.wasm` 54.5 MB, about 11.3 MB gzipped; `mcdub3.js` 226 KB; the page and importer about 31 KB). No game data. The `.wasm` holds machine-translated game code, which is the legal gate in PORT_PLAN.md section 5.
- **The page:** with no imported disc, it shows "Choose your disc image (.iso)". The image (plain XISO or a full Redump dump) is copied once into the browser's private storage (OPFS), and nothing is uploaded.
  - A progress bar shows GB copied and the current file. A warning appears if the site's storage quota looks too small.
  - The importer is `web/disc/disc-import.js`, a worker based on the NFSU2 session's `disc/`.
  - It accepts only MC3: DUB Edition (USA), by title ID `0x54540079`. It writes `mc3/disc.json` last.
  - The page deletes `disc.json` before a re-import, so an interrupted import never leaves a "complete" marker.
  - With a valid import, the page shows "Your disc: … imported <date>" and Play, plus "Import a disc again".
- **The game** (`web_host.c`, `disc_from_opfs`):
  - It mounts the browser storage at `/opfs`. It checks `disc.json` for the title ID and `default.xbe`'s SHA-256 (`d9db63bb…6c82`).
  - `/game` becomes a memory folder whose entries link to `/opfs/mc3/game/<entry>`. The save mounts sit beside them as before: UDATA on OPFS, TDATA and CACHE in memory.
  - Without a valid import (or with `WEB_DISC=http`), it falls back to the dev server's extracted copy over HTTP. The page offers that only when the server has one ("Development: play the server's extracted copy instead").
- **Tested end to end** with the real USA image:
  - `serve.py --dev-iso <file>` serves it at `/dev/disc.iso`, and the page's `?DEVISO=1` imports from there through the same worker, which also accepts a URL.
  - The import took about 70 s: 718 files, 3.6 GB.
  - The game booted from browser storage: title screen, main menu, the existing career save, the garage, then a race to the countdown, with **0 HTTP requests for disc files**.

## Play together — multiplayer (transport done; game-side netcode next)
The relay-and-bridge backbone that lets players join each other is built and verified; the piece that makes the game's own packets flow is next.

- **Relay** (`relay/relay.py`, built by the NFSU2 session; PORT_PLAN §4): a game-agnostic WebSocket forwarder. `WS /lan?room=<id>` (System Link) and `WS /roam?room=<id>` (ghosts) forward each binary frame to the other players in a room; `GET /players` / `/rooms` report counts. 8 players/room, 64 KB/frame, per-socket rate cap. No game code or data touches it, so it is the one piece safe to host publicly. Run (dev): `python relay/relay.py --port 8090`.
  - **Production:** the NFSU2 session also built a Cloudflare Workers + Durable Objects relay with the same contract (`relay/cloudflare/`, one DO per room, WebSocket Hibernation, a Registry DO for `/players`). Deploy with `cd relay/cloudflare && npx wrangler deploy` (needs the user's Cloudflare login) → `wss://mc3-relay.<sub>.workers.dev`. The page then points at it with `?RELAY=wss://<host>` — no code change, identical contract. Deploying is the user's call.
- **Host rings** (`web_net` in `web_host.c`): a TX and an RX byte ring in the game's shared memory (1 MB each, `[u16 len][bytes]` records, single producer/consumer, power-of-two wrap). The guest network layer will push TX / drain RX; `web_net_test_send` / `_recv` stand in until it does. Exports: `_web_net_tx_ring`, `_web_net_rx_ring`, `_web_net_set_up`, `_web_net_link_up`, `_web_net_test_send`, `_web_net_test_recv`.
- **Page bridge** (`mc3net` in `index.html`): a "Play together" bar (room code + Join). It opens `ws://<host>:8090/lan?room=<id>` (override with `?RELAY=`, auto-join with `?ROOM=`), drains the TX ring to the relay, writes arriving frames into the RX ring, and polls `/players` for the live count.
- **Verified end to end** against the relay, with two browser tabs:
  - Two tabs in one room: a frame sent from one arrived at the other byte-for-byte; the player count tracked join/leave.
  - With the game booted in a tab and a second raw socket as the peer: the game's TX ring forwarded a frame out to the peer, and a frame from the peer landed in the game's RX ring (`web_net_test_recv`) — both directions through the C rings.
- **Not done — the game-side hook (the hard part).** The title runs a full forcedeth/NvNet driver (`sub_0039DEB0`, `recomp_0078.c`) that drives the NIC by MMIO at `0xFEF00000`, which is dead RAM on the web build — wasm has no MMIO fault trap (native uses a VEH instruction decoder; the GPU sidesteps it with a push-buffer executor, but there is no NIC equivalent). So no packet moves yet. Two paths onto the rings above:
  - **Ghost first:** read car position/rotation/velocity from guest memory, push ~20 Hz snapshots to `/roam`, draw other players as ghosts. Bypasses the NIC, XNet and DHCP entirely — the tractable first milestone.
  - **System Link:** emulate the NvNet NIC by polling its TX ring, injecting RX frames and raising its IRQ, so the title's own stack runs unmodified and raw Ethernet frames tunnel over `/lan`. Faithful "real lobbies and races," but a large build with DHCP/XNet unknowns.

### System Link — the NvNet NIC model (in progress, `nvnet.c`)
A device model beside the USB controller (`xboxrecomp/src/usb/nvnet.c`, built into `xbox_usb`), enabled with `RECOMP_NET_LINK=1`. It polls the NIC register aperture the way the NV2A busy-bit thread does (wasm can't trap MMIO), forwards transmitted frames to the relay (`web_net` rings), and will raise the NIC interrupt with the proven OHCI ISR-call pattern (`xbox_GetConnectedInterrupt` + a worker stack + `xbox_gil_isr_begin/end`).

**Working so far:**
- The game **boots with networking on** (`RECOMP_NET_LINK=1`) to the title screen and menus — no hang.
- The title's forcedeth/NvNet driver **connects its NIC interrupt** (vector 0, ISR `0x0039E0FB`, in the driver's range).
- The NIC poll thread **runs stably** (no crash), after two real addressing bugs were fixed:
  - the NIC aperture is flat at `xbox_GetMemoryOffset() + 0xFEF00000` (offset `0x10000`), not a separate buffer (that one is Windows-only);
  - wasm memory grows on demand, so the thread **waits until the heap covers the aperture** (0 → 512 MB → 4095 MB) before touching registers, via `emscripten_get_heap_size()`.

**Current blocker (clear next step):** discovering the NIC's interrupt vector reads the connected-ISR table with a raw host pointer, which returns garbage for the KSEG (`0x80000000`-based) guest addresses the kernel stores. Fix: add a kernel helper that returns the vector whose ISR routine falls in a range, using the kernel's own (correctly translated) `BRIDGE_MEM32` — i.e. match on the routine at connect time rather than re-reading guest memory from the device thread.

**Then, in order:** read the ring layout the driver programs (regs `0x100`/`0x104`/`0x108`) when the app opens a socket in the System Link menu → capture TX frames to the relay + raise the TX-done IRQ → inject RX frames + raise the RX IRQ → a DHCP responder so XNet setup completes → two instances discover each other and race. Each is its own verifiable step; this is a staged, multi-session build. Normal play is unaffected (the model is off unless `RECOMP_NET_LINK=1`).

## How to run
- Build:
  ```
  wsl -d Ubuntu-24.04 -- bash /mnt/c/Games/mc3-web-port/rebuild.sh
  ```
- Serve:
  ```
  wsl -d Ubuntu-24.04 -- bash -lc "cd ~/mc3-web && work-dub/venv/bin/python3 web/serve.py --port 8099"
  ```
  - Add `--dev-iso '<path to the .iso>'` to test the importer (open `http://localhost:8099/?DEVISO=1`).
- Relay (for multiplayer): `wsl -d Ubuntu-24.04 -- bash -lc "cd ~/mc3-web && work-dub/venv/bin/python3 /mnt/c/Games/mc3-web-port/relay/relay.py --port 8090"`, then open the page with `?ROOM=<code>` (or use the "Play together" bar).
- Play: open http://localhost:8099/ and press Play. P = Start, Space = A, arrows for menus, W / S / A / D to drive. The key help under the game lists the rest.
- Options: `?NAME=value` in the URL sets game settings (for example `RECOMP_GL_SCALE=2`, `MC3_SKIP_MOVIES=1`, `RECOMP_WATCHDOG_SECS=40`), and `?LOG=all` shows every trace line.

## Where things are
- **Patched source:** `~/mc3-web` in WSL, branch `web`, uncommitted. The full diff is `web/web-port.patch` (copied here by every rebuild).
- **Patch scripts** in this folder, applied in order after a fresh clone and lift:
  1. `patch_web.py` (lost when the temp folder was cleared; its effect is in `web-port.patch`)
  2. `layout_fix.py`
  3. `canvas_fix.py`
  4. `webgl_fix.py`
  5. `tiled_fold.py`
  6. `input_fix.py`
  7. `icall_site.py`
  8. `map_fix.py`
  9. `map_fix2.py`
  10. `queue_fix.py`
  11. `webgl_dbg.py`
  12. `prejs_fix.py`
  13. `noinline.py`
  14. `audio_fix.py`
  15. `perf_flags.py`
  16. `ring_shadow.py`
  17. `vblank_fix.py`
  18. `spin_fix.py`
  19. `glloop_fix.py`
  20. `const_span.py`
  21. `glport_fix.py` (then the edit that makes `port` opt-in; see `web-port.patch`)
  22. `texmerge.py`
  23. `texmerge_toggle.py`
  24. `cslot.py`
  25. `ringbatch.py`
  26. `ringbatch_toggle.py`
- **Emscripten:**
  - `fetchfs_fix.py`
  - FFmpeg: `build_ffmpeg.sh`, then `install_ffmpeg.sh`
- **Native reference build:** `native_build.sh` / `native_run.sh` (Xvfb).
