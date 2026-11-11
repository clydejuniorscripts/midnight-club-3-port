/* >>> mc3-web-port: race seed (installed by install_race_seed.sh; edit
 * C:\Games\mc3-web-port\race_seed.inc.c, not this copy) */

/* ── The same random race for every lobby player (web port, 2026-11-11) ──────
 *
 * The Race Editor's "Generate Random Race" -> Create Race -> Yes runs the random-race
 * generator sub_0011D590 (thiscall, ecx = the editor, [0x4D32FC]); the menu's action
 * sub_0016F640 is only `mov ecx,[0x4D32FC]; jmp sub_0011D590` (found with race_trace.inc.c:
 * on Yes, sub_0016F640 ran once, then six rand() users -- 000669A0, 0006C3F0, 00207850,
 * 0020B4E0, 00066700, 00065480 -- and nothing else that touches rand). The course comes from
 * the C runtime's rand(), whose state is the dword at 0x0047C390 (MSVC: x = x*214013+2531011).
 * Other game code draws from it every frame, so the page can't seed it from outside; this
 * wrapper seeds it at the generator's entry instead, when the page has armed a seed
 * (web_race_seed), so the same seed gives the same course on every machine. It records the
 * state at the generator's return (web_race_seed_result): two machines that generated the
 * same course from one seed end on the same value.
 *
 * Unarmed (the default, and every caller other than the page's race start), it only forwards. */
#include <stdio.h>
#include <stdint.h>
#ifdef __EMSCRIPTEN__
#include <emscripten.h>
#else
#ifndef EMSCRIPTEN_KEEPALIVE
#define EMSCRIPTEN_KEEPALIVE
#endif
#endif

static volatile uint32_t rs_seed, rs_armed, rs_after, rs_runs;

/* arm a seed for the next random race the editor generates (one race) */
EMSCRIPTEN_KEEPALIVE void web_race_seed(uint32_t seed)
{
    rs_seed = seed;
    rs_armed = 1;
}

/* rand()'s state when the last seeded generation returned; 0 before any */
EMSCRIPTEN_KEEPALIVE uint32_t web_race_seed_result(void)
{
    return rs_after;
}

extern void sub_0011D590_gen(void);
void sub_0011D590(void)
{
    if (!rs_armed) { sub_0011D590_gen(); return; }
    rs_armed = 0;
    MEM32(0x47C390) = rs_seed;
    sub_0011D590_gen();
    rs_after = MEM32(0x47C390);
    rs_runs++;
    printf("[RACESEED] random race from seed %08X -> rand state %08X (run %u)\n",
           (unsigned)rs_seed, (unsigned)rs_after, (unsigned)rs_runs);
}
/* <<< mc3-web-port: race seed */
