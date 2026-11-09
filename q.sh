cd ~/mc3-web
grep -c "nvnet\|NvNet\|web_net\|RECOMP_NET_LINK\|xbox_GetMcpxRegs" web/web-port.patch
echo "nvnet.c in tree: $(ls -la xboxrecomp/src/usb/nvnet.c | awk '{print $5}') bytes"
