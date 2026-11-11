// social.js -- the free-roam social layer of the MC3 web port: who the player is (a player
// id kept in this browser), crews, text chat and voice chat. The relay side is
// relay/social.py (WS /social?room=, GET /crews, GET /crew/<tag>, POST /crew).
//
// Loaded in <head>, before the page's main script: the player id (window.mc3id) is ready
// before mc3ghost picks its ghost id from it. Everything else starts at DOMContentLoaded,
// once mc3net / mc3ghost exist.
//
// Keys (none of them is one of the game's; see the GTA V layout in index.html):
//   T, or Enter while driving in free-roam: open the chat box. Enter sends, Esc closes,
//   Tab switches channel (everyone in the room / crew / nearby). While the box has focus,
//   no key reaches the game.
//   N (hold): push to talk, on the voice channel picked in the M panel.
//
// URL settings: ?FAKEMIC=1 talks with a test tone instead of the microphone (testing).
// TURN (for players whose network blocks direct WebRTC): none is set. A TURN relay, e.g.
// Cloudflare's (Calls > TURN, which gives a key and short-lived credentials), goes in
// localStorage 'mc3.turn' as an RTCIceServer JSON
//     {"urls":"turn:turn.cloudflare.com:3478?transport=udp","username":"...","credential":"..."}
// or the URL: ?TURN=turn:host:3478&TURNUSER=..&TURNPASS=..  -- see TURN_NOTE below.
(function () {
  'use strict';
  const Q = new URLSearchParams(location.search);
  const lsGet = k => { try { return localStorage.getItem(k) || ''; } catch (_) { return ''; } };
  const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (_) {} };
  const hex = n => { const a = new Uint8Array(n); crypto.getRandomValues(a); return Array.from(a, b => b.toString(16).padStart(2, '0')).join(''); };

  // ── Identity: a player id and its secret, kept in this browser ─────────────────────
  // pid: 32 hex, public (others' crews and chat refer to it). key: secret; the relay keeps
  // only its hash and refuses the pid from a browser without it. gid: the id on this
  // page's position frames ('GHST'), random for each page load, so others can tell which car
  // is which; the relay learns pid <-> gid from 'hi', so the roster still maps cars to players.
  // (It was the pid's first 32 bits -- the same in every tab and window of one browser -- and a
  // page drops frames carrying its own id, so two players in one browser never saw each other,
  // whoever joined first or last: owner, 2026-11-11.) Where storage is refused, a fresh pid each visit.
  //
  // One player per open tab: identities are kept in numbered slots (slot 0: mc3.pid / mc3.key,
  // slot k: mc3.pid.k / mc3.key.k), and a tab holds its slot with a Web Lock for as long as it is
  // open. A second tab or window of the same browser finds slot 0 taken and uses slot 1 -- its own
  // player, with its own crew place and name (mc3.name.k), kept for the next time two are open.
  // (All tabs shared mc3.pid, so two players in one browser were one player to chat, crews and
  // voice: owner, 2026-11-11.) A reload asks for the slot it had first (sessionStorage).
  // Without Web Locks (old browsers): slot 0.
  const ssGet = k => { try { return sessionStorage.getItem(k) || ''; } catch (_) { return ''; } };
  const ssSet = (k, v) => { try { sessionStorage.setItem(k, v); } catch (_) {} };
  let pid = '', key = '', slot = 0;
  const sfx = k => k ? '.' + k : '';
  function useSlot(k) {
    slot = k; pid = lsGet('mc3.pid' + sfx(k)); key = lsGet('mc3.key' + sfx(k));
    if (!/^[0-9a-f]{32}$/.test(pid) || key.length < 16) { pid = hex(16); key = hex(16); lsSet('mc3.pid' + sfx(k), pid); lsSet('mc3.key' + sfx(k), key); }
    ssSet('mc3.slot', String(k));
  }
  const idReady = (async () => {
    const L = navigator.locks;
    if (!L || !L.request) { useSlot(0); return; }
    const hold = k => new Promise(got => {
      L.request('mc3-player-' + k, { ifAvailable: true }, lock => {
        got(!!lock);
        return lock ? new Promise(() => {}) : null;          // held until the tab closes
      }).catch(() => got(false));
    });
    // a reload: the page being left can still hold its lock for a moment, so wait for it
    // (up to 3 s) rather than become another player
    const want = ssGet('mc3.slot') === '' ? -1 : parseInt(ssGet('mc3.slot'), 10);
    if (want >= 0 && want < 16) {
      for (let t0 = Date.now(); Date.now() - t0 < 3000; await new Promise(r => setTimeout(r, 150)))
        if (await hold(want)) { useSlot(want); return; }
    }
    for (let k = 0; k < 16; k++) if (k !== want && await hold(k)) { useSlot(k); return; }
    useSlot(0);
  })().catch(() => useSlot(0));
  const gid = (() => { const a = new Uint32Array(1); do crypto.getRandomValues(a); while (a[0] < 2); return a[0] >>> 0; })();
  window.mc3id = { get pid() { return pid; }, gid, get key() { return key; }, get slot() { return slot; }, ready: idReady };

  const log = s => { try { (window.mc3log || []).push(s); } catch (_) {} };
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const flagImg = cc => cc ? '<img src="/flags/' + esc(cc.toLowerCase()) + '.png" alt="' + esc(cc) + '" style="height:11px;vertical-align:-1px;margin-right:4px;border-radius:2px">' : '';
  const who = p => flagImg(p.cc) + (p.crew ? '<span style="color:#ffb300;font-weight:700">[' + esc(p.crew) + ']</span> ' : '') + '<b>' + esc(p.name || 'Player') + '</b>';

  addEventListener('DOMContentLoaded', () => { Promise.race([idReady, new Promise(r => setTimeout(r, 5000))]).then(() => { if (!pid) useSlot(0); start(); }); });

  function start() {
    const net = window.mc3net, ghost = window.mc3ghost;
    if (!net || !ghost) { log('[SOCIAL] no mc3net/mc3ghost: social layer off'); return; }
    // a second player in this browser: its own name (mc3.name.<slot>); mc3.name stays the first
    // player's, which the page itself reads and writes
    if (slot > 0) {
      const first = lsGet('mc3.name');
      let mine = lsGet('mc3.name.' + slot) || (String(ghost.me.name || 'Player').slice(0, 9) + (slot + 1));
      ghost.setName(mine); lsSet('mc3.name', first); lsSet('mc3.name.' + slot, ghost.me.name);
      setInterval(() => { const n = ghost.me.name; if (n !== mine) { mine = n; lsSet('mc3.name.' + slot, n); lsSet('mc3.name', first); } }, 500);
    }
    const HTTPS = location.protocol === 'https:';
    const RELAY = Q.get('RELAY') || (HTTPS ? ('wss://relay.' + location.hostname.replace(/^(game|play|www)\./, ''))
                                           : ('ws://' + (location.hostname || 'localhost') + ':8090'));

    // ── State ──
    let ws = null, room = null, me = null, roster = new Map(), crews = [], lastHello = '', banned = null, nameNote = '';
    const S = window.mc3social = { get me() { return me; }, roster, get room() { return room; }, pid, gid, slot,
      chat: sendChat, crew: crewOp, open: openChat, close: closeChat, voice: null, _ws: () => ws, _testPos: null };

    function connect() {
      room = net.room || 'mc3';
      try { ws = new WebSocket(RELAY + '/social?room=' + encodeURIComponent(room)); } catch (_) { ws = null; return; }
      const mine = ws;
      ws.onopen = () => { hello(true); };
      ws.onclose = () => { if (ws === mine) { ws = null; roster.clear(); renderPanel(); if (!banned) setTimeout(connect, 3000); } };
      ws.onmessage = e => { if (e.data === 'pong') return; let m; try { m = JSON.parse(e.data); } catch (_) { return; } onMsg(m); };
    }
    function say(m) { if (ws && ws.readyState === 1) { ws.send(JSON.stringify(m)); return true; } return false; }
    function hello(force) {
      const g = ghost.me, h = g.name + '|' + g.cc;
      if (!force && h === lastHello) return;
      lastHello = h; nameNote = '';
      say({ t: 'hi', pid, key, gid, name: g.name, cc: g.cc, voice: !!(S.voice && S.voice.on) });
    }
    setInterval(() => {
      if ((net.room || 'mc3') !== room && ws) { const old = ws; ws = null; try { old.close(); } catch (_) {} roster.clear(); connect(); return; }
      hello(false);
      if (ws && ws.readyState === 1) ws.send('ping');
    }, 2000);

    function onMsg(m) {
      switch (m.t) {
        case 'me': {
          const was = me && me.crew ? me.crew.tag : null;
          me = m;
          const tag = me.crew ? me.crew.tag : '';
          // the crew text on this player's position frames is the crew's tag (the relay
          // enforces it too), and the M panel's crew field only shows it now
          if (ghost.me.crew !== tag) ghost.setCrew(tag);
          if (was !== null && was !== tag) sysLine(tag ? 'You are in [' + tag + '].' : 'You are not in a crew now.');
          if (wantCrew && !me.crew) { const t = wantCrew; wantCrew = null; crewOp('join', { tag: t }); }
          wantCrew = null;
          renderPanel(); break;
        }
        case 'roster': roster.clear(); for (const p of m.players) if (p.pid !== pid) roster.set(p.pid, p); renderPanel(); break;
        case 'join': case 'upd': if (m.p.pid !== pid) roster.set(m.p.pid, m.p); renderPanel(); break;
        case 'part': roster.delete(m.pid); if (S.voice) S.voice.part(m.pid); renderPanel(); break;
        case 'chat': chatLine(m); break;
        case 'sys': if (m.text) { sysLine(m.text); panelNote(m.text, false); } break;
        case 'err': sysLine(m.text || m.e, true); panelNote(m.text || m.e, true); break;
        case 'name': nameNote = m.note || ''; if (nameNote) sysLine(nameNote, true); renderPanel(); break;
        case 'banned': showBan(m); break;
        case 'crews': crews = m.list || []; renderPanel(); break;
        case 'rtc': if (S.voice) S.voice.signal(m.from, m.d); break;
        case 'talk': if (S.voice) S.voice.talk(m.from, m.ch, m.on); break;
      }
    }
    // ?CREW= from the site: join that crew if this player isn't in one (it must be open)
    let wantCrew = (Q.get('CREW') || '').replace(/[^A-Za-z0-9_ ]/g, '').trim().slice(0, 10) || null;
    function crewOp(op, a) { return say(Object.assign({ t: 'crew', op }, a || {})); }

    // ── Chat ──────────────────────────────────────────────────────────────────────────
    const CH = { room: { label: 'ALL', color: '#e8eef7' }, crew: { label: 'CREW', color: '#ffb300' }, near: { label: 'NEAR', color: '#7dffa0' } };
    const CHS = ['room', 'crew', 'near'];
    let chatCh = CHS.includes(lsGet('mc3.chatch')) ? lsGet('mc3.chatch') : 'room';
    const css = document.createElement('style');
    css.textContent =
      '#mc3chat{position:fixed;left:16px;bottom:24%;width:min(480px,calc(100vw - 32px));z-index:45;pointer-events:none;font:600 14px/1.35 Verdana,Geneva,sans-serif;color:#fff}' +
      '#mc3chat .lines{display:flex;flex-direction:column;gap:2px;max-height:40vh;overflow:hidden;justify-content:flex-end}' +
      '#mc3chat .ln{padding:2px 8px;border-radius:5px;text-shadow:0 1px 2px #000,0 0 6px rgba(0,0,0,.9);transition:opacity 1.2s;word-wrap:break-word}' +
      '#mc3chat.open .ln{opacity:1!important;background:rgba(0,0,0,.35)}' +
      '#mc3chat .ch{font-size:10px;letter-spacing:1px;margin-right:6px;padding:1px 5px;border-radius:3px;background:rgba(0,0,0,.5)}' +
      '#mc3chat .bar{display:none;margin-top:6px;pointer-events:auto;align-items:center;gap:6px;background:rgba(6,10,16,.88);border:1px solid rgba(255,157,28,.6);border-radius:8px;padding:5px 8px}' +
      '#mc3chat.open .bar{display:flex}' +
      '#mc3chat input{flex:1;min-width:0;background:transparent;border:0;outline:none;color:#fff;font:14px Verdana,Geneva,sans-serif}' +
      '#mc3chat .hint{font-size:10px;color:#9aa6b3;white-space:nowrap}' +
      '#mc3talk{position:fixed;top:12px;left:50%;transform:translateX(-50%);z-index:45;pointer-events:none;display:flex;gap:6px;flex-wrap:wrap;justify-content:center;font:600 12px Verdana,Geneva,sans-serif;color:#fff}' +
      '#mc3talk span{background:rgba(6,10,16,.78);border:1px solid rgba(125,255,160,.55);border-radius:99px;padding:3px 10px;text-shadow:0 1px 2px #000}' +
      '#mc3talk span.me{border-color:#ff9d1c}' +
      '#mc3social{position:absolute;right:18px;top:18px;width:330px;max-width:calc(100vw - 36px);max-height:calc(100vh - 36px);overflow:auto;background:rgba(8,12,18,.94);border:1px solid rgba(255,157,28,.5);border-radius:12px;padding:12px 14px;color:#dfe6ee;font:12px/1.45 Verdana,Geneva,sans-serif;box-sizing:border-box;text-align:left}' +
      '#mc3social h3{margin:0 0 8px;font:700 12px Verdana;letter-spacing:3px;color:#ffcf7a}' +
      '#mc3social h3+h3,#mc3social .sec{margin-top:14px}' +
      '#mc3social button{background:#2a2015;color:#ffcf7a;border:1px solid rgba(255,157,28,.6);border-radius:6px;padding:4px 9px;font:600 11px Verdana;cursor:pointer}' +
      '#mc3social button:hover{background:#3b2c1a}' +
      '#mc3social button.on{background:#ff9d1c;color:#111}' +
      '#mc3social input,#mc3social select{background:rgba(10,14,20,.92);color:#fff;border:1px solid rgba(255,157,28,.45);border-radius:6px;padding:4px 7px;font:12px Verdana;outline:none}' +
      '#mc3social .row{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:5px 0}' +
      '#mc3social .mem{display:flex;align-items:center;gap:6px;padding:3px 0;border-bottom:1px solid rgba(255,255,255,.06)}' +
      '#mc3social .mem .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
      '#mc3social .dot{width:7px;height:7px;border-radius:50%;background:#555;flex:none}#mc3social .dot.on{background:#3ddc6a}' +
      '#mc3social .note{min-height:16px;color:#7dffa0}#mc3social .note.err{color:#ff7a6b}' +
      '#mc3social .dim{color:#8b96a3;font-size:11px}' +
      '#mc3social .meter{height:5px;background:#222;border-radius:3px;overflow:hidden;flex:1}#mc3social .meter i{display:block;height:100%;width:0;background:#3ddc6a}';
    document.head.appendChild(css);

    const box = document.createElement('div'); box.id = 'mc3chat';
    box.innerHTML = '<div class="lines"></div><div class="bar"><span class="ch"></span><input maxlength="160" autocomplete="off" spellcheck="false" placeholder="Say something"><span class="hint">Tab channel · Enter send · Esc close</span></div>';
    document.body.appendChild(box);
    const linesEl = box.querySelector('.lines'), input = box.querySelector('input'), chEl = box.querySelector('.bar .ch');
    const talkEl = document.createElement('div'); talkEl.id = 'mc3talk'; document.body.appendChild(talkEl);
    function showCh() { const c = CH[chatCh]; chEl.textContent = c.label; chEl.style.color = c.color; }
    showCh();
    let chatOpen = false;
    function addLine(html, color) {
      const d = document.createElement('div'); d.className = 'ln'; d.innerHTML = html; if (color) d.style.color = color;
      d._t = performance.now(); linesEl.appendChild(d);
      while (linesEl.children.length > 40) linesEl.firstChild.remove();
    }
    function chatLine(m) {
      const c = CH[m.ch] || CH.room;
      addLine('<span class="ch" style="color:' + c.color + '">' + c.label + '</span>' + who(m.from) + ': <span style="font-weight:400">' + esc(m.text) + '</span>');
    }
    function sysLine(t, bad) { addLine('<span style="font-weight:400;font-style:italic">' + esc(t) + '</span>', bad ? '#ff9a8b' : '#9fe8ff'); }
    // closed: a line stays 10 s, then fades
    setInterval(() => { const now = performance.now();
      for (const d of linesEl.children) d.style.opacity = chatOpen || now - d._t < 10000 ? '1' : '0'; }, 500);
    function openChat(ch) {
      if (banned) return;
      if (ch && CH[ch]) { chatCh = ch; showCh(); }
      chatOpen = true; box.classList.add('open');
      // the keys held now (W, A ...) would stay held while the player types: let them go
      try { dispatchEvent(new Event('blur')); } catch (_) {}
      input.focus();                                // now: a Tab right after T must find the box focused
    }
    function closeChat() { chatOpen = false; box.classList.remove('open'); input.value = ''; input.blur(); }
    function sendChat(text, ch) {
      text = String(text || '').trim().slice(0, 160); if (!text) return false;
      if (!say({ t: 'chat', ch: ch || chatCh, text })) { sysLine('Not connected to the chat server.', true); return false; }
      return true;
    }
    const inRoam = () => { try { return window.mc3h && mc3h.mode() === 0 && !!(ghost.engine && ghost.engine.live); } catch (_) { return false; } };
    const typing = () => { const t = document.activeElement; return t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName); };
    const mapOpen = () => { const m = document.getElementById('mc3map'); return !!m && m.style.display !== 'none'; };

    // capture phase, registered before the page's own key handlers: the game never sees
    // the chat and talk keys, and nothing typed in the box reaches it either
    addEventListener('keydown', e => {
      if (document.activeElement === input) {
        if (e.code === 'Enter' || e.code === 'NumpadEnter') { e.preventDefault(); e.stopImmediatePropagation(); sendChat(input.value); closeChat(); }
        else if (e.code === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); closeChat(); }
        else if (e.code === 'Tab') { e.preventDefault(); e.stopImmediatePropagation(); chatCh = CHS[(CHS.indexOf(chatCh) + (e.shiftKey ? 2 : 1)) % 3]; lsSet('mc3.chatch', chatCh); showCh(); }
        else e.stopImmediatePropagation();          // typing: for the box only
        return;
      }
      if (typing() || e.ctrlKey || e.altKey || e.metaKey) return;
      if (e.code === 'KeyT' && !mapOpen()) { e.preventDefault(); e.stopImmediatePropagation(); openChat(); return; }
      if ((e.code === 'Enter' || e.code === 'NumpadEnter') && !e.repeat && !mapOpen() && inRoam()) { e.preventDefault(); e.stopImmediatePropagation(); openChat(); return; }
      if (e.code === PTT) { e.preventDefault(); e.stopImmediatePropagation(); if (!e.repeat && S.voice) S.voice.ptt(true); }
    }, true);
    addEventListener('keyup', e => { if (e.code === PTT) { e.stopImmediatePropagation(); if (S.voice) S.voice.ptt(false); } }, true);
    addEventListener('blur', () => { if (S.voice) S.voice.ptt(false); });
    input.addEventListener('blur', () => { if (chatOpen && !input.value) setTimeout(() => { if (document.activeElement !== input) closeChat(); }, 150); });

    // ── The M panel: crew and voice ───────────────────────────────────────────────────
    const PTT = 'KeyN';
    const panel = document.createElement('div'); panel.id = 'mc3social';
    // clicks in the panel are the panel's (the map underneath doesn't close)
    panel.addEventListener('pointerdown', e => e.stopPropagation());
    const host = document.getElementById('mc3map');
    if (host) host.appendChild(panel);
    // the old free-text crew field shows the crew's tag now; the crew is managed here
    const crewIn = host && host.querySelector('input[placeholder="Crew name"]');
    if (crewIn) { crewIn.readOnly = true; crewIn.title = "Your crew's tag (manage your crew in the CREW panel)"; crewIn.placeholder = 'No crew'; crewIn.style.opacity = '.75'; }
    let note = '', noteErr = false, noteT = 0;
    function panelNote(t, bad) { note = t; noteErr = bad; noteT = performance.now(); renderPanel(); }
    let lastCrewsAsk = 0;
    if (host) new MutationObserver(() => { if (mapOpen()) { if (performance.now() - lastCrewsAsk > 5000) { lastCrewsAsk = performance.now(); say({ t: 'crews' }); } renderPanel(); } })
      .observe(host, { attributes: true, attributeFilter: ['style'] });

    function renderPanel() {
      if (!host || !mapOpen()) return;
      const fa = document.activeElement;                       // never under the player's typing
      if (panel.contains(fa) && /^(INPUT|SELECT)$/.test(fa.tagName) && fa.type !== 'checkbox') return;
      const V = S.voice, c = me && me.crew, lead = c && c.leader === pid;
      let h = '<h3>NAME</h3>';
      const gname = ghost.me.name;
      if (me && me.claimed && me.claimed === gname) h += '<div class="row"><b>' + esc(gname) + '</b><span style="color:#7dffa0">✓ claimed: only you can use it</span><button data-op="unclaim">Let go</button></div>';
      else if (nameNote) h += '<div class="note err">' + esc(nameNote) + '</div>';
      else h += '<div class="row"><b>' + esc(gname) + '</b><button data-op="claim">Claim this name</button></div><div class="dim">Claimed, nobody else can use it' +
                (me && me.claimed ? ' (you hold <b>' + esc(me.claimed) + '</b> now; claiming moves it)' : '') + '.</div>';
      h += '<h3 class="sec">CREW</h3>';
      if (!ws || ws.readyState !== 1) h += '<div class="dim">Connecting to the crew server…</div>';
      else if (!c) {
        h += '<div class="row"><input id="sxTag" maxlength="10" placeholder="Crew tag (2-10)" style="width:120px">' +
             '<button data-op="create">Create</button><label class="dim"><input type="checkbox" id="sxInv"> invite only</label></div>';
        if (me && me.invites && me.invites.length) {
          h += '<div class="sec dim">INVITES</div>';
          for (const iv of me.invites) h += '<div class="mem"><span class="nm"><b style="color:#ffb300">[' + esc(iv.tag) + ']</b> from ' + esc(iv.by) + '</span>' +
            '<button data-op="join" data-tag="' + esc(iv.tag) + '">Join</button><button data-op="decline" data-tag="' + esc(iv.tag) + '">No</button></div>';
        }
        h += '<div class="sec dim">CREWS</div>';
        if (!crews.length) h += '<div class="dim">No crews yet. Make the first.</div>';
        for (const k of crews) h += '<div class="mem"><span class="nm"><b style="color:#ffb300">[' + esc(k.tag) + ']</b> ' + esc(k.name || '') +
          ' <span class="dim">' + k.members + ' member' + (k.members === 1 ? '' : 's') + ', ' + k.online + ' online</span></span>' +
          (k.open ? '<button data-op="join" data-tag="' + esc(k.tag) + '">Join</button>' : '<span class="dim">invite only</span>') + '</div>';
      } else {
        h += '<div class="row"><b style="color:#ffb300;font-size:15px">[' + esc(c.tag) + ']</b> <span>' + esc(c.name || '') + '</span>' +
             '<span class="dim">' + c.members.length + ' member' + (c.members.length === 1 ? '' : 's') + (lead ? ' · you lead' : '') + '</span></div>';
        if (lead) h += '<div class="row"><label class="dim"><input type="checkbox" id="sxOpen"' + (c.open ? ' checked' : '') + '> anyone can join (else invite only)</label></div>';
        for (const mm of c.members) h += '<div class="mem"><span class="dot' + (mm.online ? ' on' : '') + '"></span><span class="nm">' + flagImg(mm.cc) + esc(mm.name) +
          (mm.role === 'leader' ? ' <span style="color:#ffcf7a">★ leader</span>' : '') + (mm.pid === pid ? ' <span class="dim">(you)</span>' : '') + '</span>' +
          (lead && mm.pid !== pid ? '<button data-op="leader" data-pid="' + mm.pid + '" title="Make leader">★</button><button data-op="kick" data-pid="' + mm.pid + '" title="Remove from crew">✕</button>' : '') + '</div>';
        const mates = new Set(c.members.map(x => x.pid));
        const pick = [...roster.values()].filter(p => !mates.has(p.pid));
        h += '<div class="row"><select id="sxWho" style="flex:1;min-width:0">' + (pick.length ? pick.map(p => '<option value="' + p.pid + '">' + esc((p.crew ? '[' + p.crew + '] ' : '') + p.name) + '</option>').join('') : '<option value="">No one else here</option>') +
             '</select><button data-op="invite"' + (pick.length ? '' : ' disabled') + '>Invite</button></div>';
        h += '<div class="row"><button data-op="leave">Leave crew</button></div>';
      }
      if (note && performance.now() - noteT < 8000) h += '<div class="note' + (noteErr ? ' err' : '') + '">' + esc(note) + '</div>';
      // voice
      h += '<h3 class="sec">VOICE</h3>';
      h += '<div class="row"><button data-op="voice" class="' + (V && V.on ? 'on' : '') + '">' + (V && V.on ? 'Voice on' : 'Voice off') + '</button>' +
           '<select id="sxVch">' + [['near', 'Nearby (by distance)'], ['crew', 'Crew'], ['room', 'Everyone here']].map(([v, l]) => '<option value="' + v + '"' + (V && V.ch === v ? ' selected' : '') + '>' + l + '</option>').join('') + '</select></div>';
      h += '<div class="row dim">Hold <b style="color:#ffcf7a">N</b> to talk' + (V && V.on ? ' · <span id="sxPeers">' + V.peerCount() + ' connected</span>' : '') + '</div>';
      if (V && V.on) h += '<div class="row"><span class="dim">mic</span><span class="meter"><i id="sxMeter"></i></span></div>';
      if (V && V.err) h += '<div class="note err">' + esc(V.err) + '</div>';
      h += '<div class="dim" style="margin-top:6px">' + (TURN.length ? 'TURN relay set.' : 'No TURN relay set: on some networks voice will not connect.') + '</div>';
      h += '<h3 class="sec">CHAT</h3><div class="dim">T (or Enter while driving) to chat. Tab: everyone / crew / nearby.</div>';
      h += '<div class="dim" style="margin-top:6px">' + (roster.size + 1) + ' in room "' + esc(room || '') + '"</div>';
      panel.innerHTML = h;
    }
    panel.addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      const op = b.dataset.op;
      if (op === 'claim' || op === 'unclaim') say({ t: 'claim', on: op === 'claim' });
      else if (op === 'create') { const t = (panel.querySelector('#sxTag').value || '').trim(); crewOp('create', { tag: t, open: !panel.querySelector('#sxInv').checked }); }
      else if (op === 'join' || op === 'decline') crewOp(op, { tag: b.dataset.tag });
      else if (op === 'invite') { const p = panel.querySelector('#sxWho').value; if (p) crewOp('invite', { pid: p }); }
      else if (op === 'kick' || op === 'leader') crewOp(op, { pid: b.dataset.pid });
      else if (op === 'leave') { if (confirm('Leave your crew?')) crewOp('leave'); }
      else if (op === 'voice') { S.voice.toggle(); }
      setTimeout(() => { document.activeElement && document.activeElement.blur && panel.contains(document.activeElement) && document.activeElement.blur(); }, 0);
    });
    panel.addEventListener('change', e => {
      if (e.target.id === 'sxOpen') crewOp('open', { open: e.target.checked });
      if (e.target.id === 'sxVch') { S.voice.ch = e.target.value; lsSet('mc3.voicech', e.target.value); }
      if (e.target.tagName === 'SELECT' || e.target.type === 'checkbox') e.target.blur();
    });
    setInterval(() => { if (mapOpen()) renderPanel(); }, 2000);

    // ── Voice: WebRTC between players, signalled through the relay ──────────────────────
    // A mesh: each player connects straight to the others it may talk with (crew mates,
    // players nearby, the room), at most MAX_PEERS. One audio track each way; it carries the
    // microphone only while N is held and only to the peers the chosen channel reaches
    // (RTCRtpSender.replaceTrack), so crew talk is never sent to anyone outside the crew.
    // The listener sets each speaker's volume: nearby by distance (VOICE_RANGE), crew and
    // everyone at full volume.
    const TURN_NOTE = 'TURN: localStorage mc3.turn = RTCIceServer JSON, or ?TURN=&TURNUSER=&TURNPASS=';
    const TURN = (() => {
      try { if (Q.get('TURN')) return [{ urls: Q.get('TURN'), username: Q.get('TURNUSER') || undefined, credential: Q.get('TURNPASS') || undefined }]; } catch (_) {}
      try { const t = JSON.parse(lsGet('mc3.turn') || 'null'); if (t) return Array.isArray(t) ? t : [t]; } catch (_) {}
      return [];
    })();
    const ICE = [{ urls: ['stun:stun.cloudflare.com:3478', 'stun:stun.l.google.com:19302'] }].concat(TURN);
    const VOICE_RANGE = 200, MAX_PEERS = 16;
    const V = S.voice = {
      on: false, ch: ['near', 'crew', 'room'].includes(lsGet('mc3.voicech')) ? lsGet('mc3.voicech') : 'near',
      talking: false, err: '', peers: new Map(), speaking: new Map(), mic: null, micStream: null, actx: null, analyser: null,
      peerCount() { let n = 0; for (const p of this.peers.values()) if (p.pc.connectionState === 'connected') n++; return n; },
      toggle() { this.on ? this.stop() : this.startVoice(); },
      async startVoice() {
        this.err = '';
        try {
          if (Q.get('FAKEMIC') === '1') {                  // a test tone, for testing without a microphone
            this.actx = this.actx || new AudioContext();
            const o = this.actx.createOscillator(), g = this.actx.createGain(), d = this.actx.createMediaStreamDestination();
            o.frequency.value = 440; g.gain.value = 0.2; o.connect(g); g.connect(d); o.start(); this.micStream = d.stream;
          } else {
            this.micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
          }
        } catch (e) { this.err = 'Microphone: ' + (e && e.message || e); renderPanel(); return; }
        this.mic = this.micStream.getAudioTracks()[0];
        try { this.actx = this.actx || new AudioContext(); const s = this.actx.createMediaStreamSource(this.micStream);
              this.analyser = this.actx.createAnalyser(); this.analyser.fftSize = 512; s.connect(this.analyser); } catch (_) {}
        this.on = true; say({ t: 'voice', on: true }); log('[SOCIAL] voice on (' + V.ch + ')'); renderPanel();
      },
      stop() {
        this.ptt(false);
        for (const id of [...this.peers.keys()]) { say({ t: 'rtc', to: id, d: { bye: 1 } }); this.drop(id); }
        if (this.micStream) for (const t of this.micStream.getTracks()) t.stop();
        this.mic = this.micStream = this.analyser = null; this.on = false; say({ t: 'voice', on: false }); renderPanel();
      },
      // who this player may talk with, nearest/most relevant first
      wanted() {
        const mine = me && me.crew ? me.crew.tag : '', out = [], seen = new Set();
        const add = p => { if (!seen.has(p.pid) && out.length < MAX_PEERS) { seen.add(p.pid); out.push(p.pid); } };
        const list = [...roster.values()].filter(p => p.v);
        for (const p of list) if (mine && p.crew === mine) add(p);
        const d = list.map(p => [p, dist(p)]).filter(x => x[1] != null && x[1] < VOICE_RANGE * 1.5).sort((a, b) => a[1] - b[1]);
        for (const [p] of d) add(p);
        for (const p of list) add(p);                     // the room, while there is room
        return out;
      },
      peer(id, create) {
        let p = this.peers.get(id);
        if (p || !create) return p;
        const pc = new RTCPeerConnection({ iceServers: ICE });
        p = { pc, polite: pid > id, makingOffer: false, ignoreOffer: false, sender: null, audio: new Audio(), since: performance.now() };
        p.audio.autoplay = true; p.audio.volume = 0;
        this.peers.set(id, p);
        pc.onicecandidate = e => say({ t: 'rtc', to: id, d: { cand: e.candidate } });
        pc.ontrack = e => { p.audio.srcObject = e.streams[0] || new MediaStream([e.track]); p.audio.play().catch(() => {}); };
        pc.onnegotiationneeded = async () => {
          try { p.makingOffer = true; await pc.setLocalDescription(); say({ t: 'rtc', to: id, d: { desc: pc.localDescription } }); }
          catch (e) { log('[SOCIAL] voice offer: ' + e); } finally { p.makingOffer = false; }
        };
        pc.onconnectionstatechange = () => { if (pc.connectionState === 'failed') { try { pc.restartIce(); } catch (_) {} } renderPanel(); };
        return p;
      },
      call(id) { const p = this.peer(id, true); if (!p.sender) { const t = p.pc.addTransceiver('audio', { direction: 'sendrecv' }); p.sender = t.sender; this.gate(id, p); } },
      async signal(from, d) {
        if (!d) return;
        if (d.bye) { this.drop(from); return; }
        if (!this.on) { if (d.desc && d.desc.type === 'offer') say({ t: 'rtc', to: from, d: { bye: 1 } }); return; }
        const p = this.peer(from, true), pc = p.pc;
        try {
          if (d.desc) {
            const collision = d.desc.type === 'offer' && (p.makingOffer || pc.signalingState !== 'stable');
            p.ignoreOffer = !p.polite && collision;
            if (p.ignoreOffer) return;
            await pc.setRemoteDescription(d.desc);
            if (!p.sender) { const t = pc.getTransceivers().find(t => t.receiver.track && t.receiver.track.kind === 'audio');
                             if (t) { t.direction = 'sendrecv'; p.sender = t.sender; this.gate(from, p); } }
            if (d.desc.type === 'offer') { await pc.setLocalDescription(); say({ t: 'rtc', to: from, d: { desc: pc.localDescription } }); }
          } else if (d.cand !== undefined) {
            try { await pc.addIceCandidate(d.cand); } catch (e) { if (!p.ignoreOffer) throw e; }
          }
        } catch (e) { log('[SOCIAL] voice signal: ' + e); }
      },
      drop(id) { const p = this.peers.get(id); if (!p) return; try { p.pc.close(); } catch (_) {} p.audio.srcObject = null; this.peers.delete(id); this.speaking.delete(id); },
      part(id) { this.drop(id); this.speaking.delete(id); },
      // does the channel being talked on reach this peer?
      reaches(id) {
        const r = roster.get(id); if (!r) return false;
        if (this.ch === 'room') return true;
        if (this.ch === 'crew') { const mine = me && me.crew ? me.crew.tag : ''; return !!mine && r.crew === mine; }
        const dd = dist(r); return dd != null && dd <= VOICE_RANGE;
      },
      gate(id, p) { if (p.sender) { const t = this.talking && this.mic && this.reaches(id) ? this.mic : null; if (p.sender.track !== t) p.sender.replaceTrack(t).catch(() => {}); } },
      ptt(down) {
        if (!this.on) { if (down) sysLine('Voice is off: turn it on in the M panel.', true); return; }
        if (this.talking === down) return;
        this.talking = down; say({ t: 'talk', ch: this.ch, on: down });
        for (const [id, p] of this.peers) this.gate(id, p);
        renderTalk();
      },
      talk(from, ch, on) { if (on) this.speaking.set(from, ch); else this.speaking.delete(from); renderTalk(); },
      tick() {
        if (!this.on) return;
        const want = this.wanted(), keep = new Set(want), now = performance.now();
        for (const id of want) if (!this.peers.has(id) && pid < id) this.call(id);       // the lower id calls
        for (const id of want) if (!this.peers.has(id) && pid > id && !(this._asked && now - (this._asked.get(id) || 0) < 8000)) {
          (this._asked = this._asked || new Map()).set(id, now); say({ t: 'rtc', to: id, d: { hey: 1 } }); }   // the other side calls
        for (const [id, p] of this.peers) {
          if (!roster.has(id) || (!keep.has(id) && now - p.since > 15000 && this.peers.size > MAX_PEERS)) { say({ t: 'rtc', to: id, d: { bye: 1 } }); this.drop(id); continue; }
          this.gate(id, p);
          // what this player hears: who is talking to them, and how loud
          const ch = this.speaking.get(id), r = roster.get(id);
          let vol = 0;
          if (ch === 'room') vol = 1;
          else if (ch === 'crew') vol = me && me.crew && r && r.crew === me.crew.tag ? 1 : 0;
          else if (ch === 'near') { const dd = dist(r); vol = dd == null ? 0 : Math.pow(Math.max(0, 1 - dd / VOICE_RANGE), 1.3); }
          p.audio.volume = Math.max(0, Math.min(1, vol));
        }
        renderTalk();
      },
    };
    // "hey": the other side wants a call and we are the caller (the lower id)
    const sig0 = V.signal.bind(V);
    V.signal = (from, d) => { if (d && d.hey) { if (V.on && pid < from && !V.peers.has(from)) V.call(from); return; } return sig0(from, d); };
    setInterval(() => V.tick(), 500);
    // mic level in the panel
    (function meter() { requestAnimationFrame(meter); const el = document.getElementById('sxMeter');
      if (!el || !V.analyser) return; const a = new Uint8Array(V.analyser.fftSize); V.analyser.getByteTimeDomainData(a);
      let m = 0; for (const x of a) m = Math.max(m, Math.abs(x - 128)); el.style.width = Math.min(100, m / 1.28 * 1.6) + '%'; })();

    // distance to another player (metres) from the positions the page already has, or null
    function myPos() { if (S._testPos) return S._testPos; const p = ghost.pos; return p ? [p[0], p[2]] : null; }
    function dist(r) {
      if (!r) return null;
      const mp = myPos(); if (!mp) return null;
      const o = (S._testOthers && S._testOthers.get(r.gid)) || ghost.others.get(r.gid);
      if (!o || !Number.isFinite(o.x)) return null;
      return Math.hypot(o.x - mp[0], o.z - mp[1]);
    }
    // a ban: the number and reason, over everything; the chat stays shut
    function showBan(m) {
      banned = m;
      const d = document.createElement('div');
      d.style.cssText = 'position:fixed;inset:0;z-index:100;background:rgba(4,6,10,.94);display:flex;align-items:center;justify-content:center;color:#eee;font:15px/1.5 Verdana,sans-serif;text-align:center';
      d.innerHTML = '<div style="max-width:520px;padding:28px;border:1px solid #c0392b;border-radius:12px;background:#140b0b">' +
        '<div style="font:800 22px Verdana;letter-spacing:3px;color:#ff6b5b;margin-bottom:12px">BANNED</div>' +
        '<div>This player is banned from playing online' + (m.until ? ' until <b>' + esc(new Date(m.until * 1000).toLocaleString()) + '</b>' : '') + '.</div>' +
        (m.reason ? '<div style="margin-top:10px">Reason: <b>' + esc(m.reason) + '</b></div>' : '') +
        '<div style="margin-top:14px;color:#aaa;font-size:13px">Ban number <b>#' + esc(m.n) + '</b>. Quote it if you ask the host about it.</div></div>';
      document.body.appendChild(d);
      closeChat(); if (S.voice && S.voice.on) S.voice.stop();
      log('[SOCIAL] banned #' + m.n + (m.reason ? ': ' + m.reason : ''));
    }
    const CHN = { near: 'NEARBY', crew: 'CREW', room: 'EVERYONE' };
    function renderTalk() {
      let h = '';
      if (V.talking) h += '<span class="me">🎙 ' + CHN[V.ch] + '</span>';
      for (const [id, ch] of V.speaking) { const r = roster.get(id); const p = V.peers.get(id);
        if (r && p && p.audio.volume > 0.02) h += '<span>🔊 ' + esc((r.crew ? '[' + r.crew + '] ' : '') + r.name) + ' <small style="color:#9aa6b3">' + CHN[ch] + '</small></span>'; }
      if (talkEl._h !== h) { talkEl._h = h; talkEl.innerHTML = h; }
    }

    connect();
    log('[SOCIAL] player ' + pid.slice(0, 8) + (slot ? ' (player ' + (slot + 1) + ' in this browser)' : '') + ' · chat T · talk N');
  }
})();
