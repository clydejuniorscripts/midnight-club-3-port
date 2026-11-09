cd ~/mc3-web
echo "===== EMSCRIPTEN memory base/offset (2255-2350) ====="
sed -n 2255,2350p xboxrecomp/src/kernel/xbox_memory_layout.c | grep -nE "EMSCRIPTEN|g_memory_base|g_memory_offset|XBOX_MAP_START|GLOBAL_BASE|emscripten_|sbrk|=.*0x|aperture|mcpx|MCPX|nv2a|commit" | head -40
echo "===== how is the MCPX aperture committed on EMSCRIPTEN? (search near 2773-2890) ====="
sed -n 2770,2890p xboxrecomp/src/kernel/xbox_memory_layout.c | grep -nE "EMSCRIPTEN|#if|#else|#endif|mcpx|MCPX|g_memory_offset|XBOX_MCPX|aperture|memset|committed|flat" | head -30
echo "===== what does xbox_GetMemoryOffset return? ====="
grep -n "xbox_GetMemoryOffset" xboxrecomp/src/kernel/xbox_memory_layout.c
