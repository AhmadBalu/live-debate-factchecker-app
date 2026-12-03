/* The server owns all seats, turns, votes and points. This file renders its snapshots. */
'use strict';
const app = document.getElementById('app');
const dialog = document.getElementById('confirm-dialog');
const notice = document.getElementById('notice');
const roomCode = decodeURIComponent(location.pathname.split('/')[2] || '').toUpperCase();
const compact = matchMedia('(max-width: 850px)');
let historyLimit = 5;
let inputMode = 'mic';
let typedDraft = '';
let capturePhase = 'idle';
let lastClip = null;
let voiceRequest = null;
const recognitionAPI = window.SpeechRecognition || window.webkitSpeechRecognition;
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const byId = id => document.getElementById(id);
let identity, state, config = {}, theme = 'studio', menuMode = 'create';
let clockOffset = 0, serial = 0, applied = 0, busy = false, pollRunning = false;
let viewKey = '', offline = false, lastTurn, notificationTimer;
let activeCapture, speechHint = '', typedOnly = false, lastPhrase, sendOrder = Promise.resolve();
let receiptId = null, receiptSince = 0, showFullHistory = false, holdActive = false;
const shownReceipts = new Set();
const fragments = new Map();
function getCached(key, fallback = '') {
  try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
}
function setCached(key, value) {
  try { localStorage.setItem(key, value); } catch { /* Identity is kept in this tab too. */ }
}
function storageKey(){ return 'miccheck.room.' + roomCode; }
function announce(message) {
  clearTimeout(notificationTimer);
  notice.textContent = message; notice.hidden = false;
  notificationTimer = setTimeout(() => { notice.hidden = true; }, 5200);
}
function replace(id, html, key = html) {
  const el = byId(id);
  if (el && fragments.get(id) !== key) {
    const expanded = el.querySelector('.seat-settings')?.open;
    const expandedReceipts = new Set([...el.querySelectorAll('details[data-receipt][open]')].map(node=>node.dataset.receipt));
    el.innerHTML = html;
    if (expanded && el.querySelector('.seat-settings')) el.querySelector('.seat-settings').open = true;
    for(const node of el.querySelectorAll('details[data-receipt]')) node.open = expandedReceipts.has(node.dataset.receipt);
    fragments.set(id, key);
  }
  if (el && id === 'player-console') el.hidden = !html;
}
function button(action, label, extra = '', attrs = '') {
  return '<button type="button" class="button ' + extra + '" data-action="' + action + '" ' + attrs + '>' + label + '</button>';
}
function soundButton() {
  return button('sound', window.DebateStage?.soundEnabled() === false ? 'Sound off' : 'Sound on', 'secondary sound-toggle', 'aria-label="Toggle game sounds"');
}
function setTheme(value) {
  theme = value; const visual = theme === 'vhs' ? 'lounge' : 'studio';
  document.documentElement.dataset.theme = visual;
  document.body.dataset.theme = visual;
}
function renderStage(element, details) {
  if (!element || !window.DebateStage) return;
  if (!element.dataset.mounted) { window.DebateStage.mount(element); element.dataset.mounted='1'; }
  window.DebateStage.update(element, {theme:theme === 'vhs' ? 'lounge' : 'studio', ...details});
}
function initView(key, html) {
  if (viewKey === key) return false;
  viewKey = key; fragments.clear(); app.innerHTML = html;
  return true;
}
const visibleName = p => esc(p?.name || 'Guest');
const me = () => state?.players.find(p => p.id === identity?.id);
const seats = () => state.players.filter(p => p.seat != null).sort((a,b) => a.seat-b.seat);
const host = () => !!identity && state?.owner === identity.id;
const canSpeak = () => !offline && state?.phase === 'live' && state.turn?.player === identity?.id && Date.now()+clockOffset < state.turn.endsAt;
function themePicker(action = 'pickTheme') {
  return '<div class="theme-picker controls" aria-label="Room theme">' +
    [['studio','Daylight Studio'],['vhs','VHS Lounge']].map(([key,label]) => button(action,label,theme === key ? 'selected' : 'secondary','data-value="'+key+'" aria-pressed="'+(theme===key)+'"')).join('')+'</div>';
}
function home() {
  document.body.dataset.phase = 'menu'; document.body.dataset.role = 'guest';
  initView('menu','<div class="menu"><header class="topbar"><span class="brand">Mic Check!</span><div id="audio-controls"></div></header><div class="menu-layout"><div class="menu-art stage-shell" id="stage"></div><section class="menu-form panel"><div class="controls" id="tabs"></div><div id="home-form"></div></section></div></div>');
  replace('audio-controls',soundButton());
  replace('tabs',config.guestGateway?'':button('createTab','Create room',menuMode === 'create'?'selected':'secondary')+button('joinTab','Join room',menuMode === 'join'?'selected':'secondary'));
  const create = menuMode === 'create';
  replace('home-form','<h1>'+ (create?'Open a debate room':'Join a debate room') +'</h1><form id="entry-form">'+(create?'<label class="field">Room name<input name="room" required maxlength="64" placeholder="The Break Room" value="The Break Room"></label><label class="field">Your name<input name="name" required maxlength="32" autocomplete="nickname" placeholder="Host name" value="'+esc(getCached('miccheck.name'))+'"></label><fieldset><legend>Room theme</legend><div id="menu-themes"></div></fieldset>':'<label class="field">Room code<input name="code" required maxlength="12" autocomplete="off" autocapitalize="characters" placeholder="Enter code"></label>')+'<button type="submit" class="button primary">'+(create?'Create room':'Continue')+'</button></form>',menuMode);
  replace('menu-themes',themePicker());
  renderStage(byId('stage'), {phase:'lobby',seats:[null,null,null,null]});
}
function joinScreen() {
  document.body.dataset.phase = 'menu'; document.body.dataset.role = 'guest';
  initView('join','<div class="menu"><header class="topbar"><a href="/" class="brand">Mic Check!</a></header><div class="menu-layout"><div class="menu-art stage-shell" id="stage"></div><section class="menu-form panel"><span class="eyebrow">Room '+esc(roomCode)+'</span><h1>Join the room</h1><form id="join-form"><label class="field">Your name<input required maxlength="32" name="name" autocomplete="nickname" placeholder="Display name" value="'+esc(getCached('miccheck.name'))+'"></label><button class="button primary">Join as spectator</button></form></section></div></div>');
  renderStage(byId('stage'),{phase:'lobby',seats:[null,null,null,null]});
}
async function api(url, data, authenticated=false) {
  const headers = {};
  if (data !== undefined) headers['Content-Type']='application/json';
  if (authenticated) headers.Authorization = 'Bearer '+identity.token;
  const res = await fetch(url,{method:data===undefined?'GET':'POST',headers,body:data===undefined?undefined:JSON.stringify(data),cache:'no-store'});
  let result; try { result = await res.json(); } catch { result = {}; }
  if (!res.ok) {
    const err = new Error(typeof result.detail==='string'?result.detail:'Could not complete this request.');
    err.status = res.status; throw err;
  }
  return result;
}
async function enter(url, data) {
  const member = await api(url,data); const key = 'miccheck.room.'+member.code.toUpperCase();
  setCached(key,JSON.stringify(member)); setCached('miccheck.name',data.name === undefined ? '' : (data.owner ?? data.name));
  if (roomCode && roomCode === member.code.toUpperCase()) { identity = member; await refresh(); }
  else { location.assign('/room/'+encodeURIComponent(member.code)); }
}
function invalidateIdentity() {
  setCached(storageKey(),''); identity=null;state=null;stopCapture(false);joinScreen();
}
async function refresh() {
  if (!identity || pollRunning) return;
  pollRunning=true;
  const req=++serial;
  try {
    const next = await api('/game/'+encodeURIComponent(roomCode)+'/state',undefined,true);
    offline=false; apply(next,req);
  } catch(err) {
    if(err.status===401 || err.status===403) { invalidateIdentity(); announce('Your seat link expired. Join the room again.'); }
    else if(err.status===404){ invalidateIdentity(); announce('This room is no longer available.'); }
    else { offline=true; if(state) draw(); else announce('Trying to reconnect to the room…'); }
  } finally {pollRunning=false;}
}
async function act(action, extras={}) {
  const req=++serial;
  const next=await api('/game/'+encodeURIComponent(roomCode)+'/act',{action,...extras},true);
  apply(next,req);
}
function apply(next, req) {
  if(req < applied || !identity) return;
  applied=req; const previous=lastTurn; state=next;
  if (activeCapture?.mode==='test' && (!me() || me().seat==null || state.phase!=='lobby')) stopCapture(false);
  if (Number.isFinite(state.now)) clockOffset=state.now-Date.now();
  lastTurn=state.turn?.id;
  if(previous!==lastTurn) {
    stopCapture(false); lastPhrase=null; speechHint=''; holdActive=false;lastClip=null;capturePhase='idle';typedDraft='';
  }
  const latest = state.turn?.phrases?.at(-1);
  if(lastClip && state.turn?.phrases?.some(p=>p.id==='audio-'+lastClip.clip)){
    speechHint='Sent · '+state.turn.phrases.find(p=>p.id==='audio-'+lastClip.clip).text;
    lastClip=null;
  }
  lastPhrase = latest?.id || null;
  if (latest && !speechHint) speechHint = 'Last phrase · ' + latest.text;
  setTheme(state.theme);
  draw();
}
let invitePath = "auto";
function httpsInvite(){
  return config.httpsTestUrl || (config.publicBaseUrl?.startsWith('https://') ? config.publicBaseUrl : '');
}
function inviteUrl() {
  const base = invitePath === "wifi" ? config.wifiBaseUrl : httpsInvite();
  try { return new URL('/room/'+encodeURIComponent(state.code),base || config.publicBaseUrl || location.origin).href; }
  catch { return location.origin+'/room/'+encodeURIComponent(state.code); }
}
function phoneWarning() {
  const url=new URL(inviteUrl());
  if(['localhost','127.0.0.1','[::1]'].includes(url.hostname)) return '<p class="status">Computer-only preview. Set a phone-reachable HTTPS room address to join from another device.</p>';
  if(url.protocol!=='https:') return '<p class="status">Join on the same Wi-Fi. Use the phone recorder or choose a voice clip.</p>';
  return '<p class="invite-hint">Scan with your phone camera. Open in Safari or Chrome for live microphone access.</p>';
}
function requestPanel() {
  const pending=state.players.filter(p=>p.requested && p.seat==null);
  if(!pending.length) return '';
  return '<section class="panel requests"><h3>Mic requests</h3>'+pending.map(p=>'<div class="request-row"><strong>'+visibleName(p)+'</strong><div class="controls">'+button('remove','Decline','', 'data-target="'+esc(p.id)+'"')+button('approve','Approve','primary','data-target="'+esc(p.id)+'" '+(seats().length===4?'disabled':''))+'</div></div>').join('')+'</section>';
}
function lobbyAside() {
  const url=inviteUrl();
  const routes = httpsInvite() && config.wifiBaseUrl
    ? '<div class="controls invite-path">'+['auto','wifi'].map(k=>button('invitePath',k==='auto'?'HTTPS mic':'Same Wi-Fi',k===invitePath?'selected':'','data-value="'+k+'" aria-pressed="'+(k===invitePath)+'"')).join('')+'</div>' : '';
  const join='<section class="panel invite-panel"><h2>Join the room</h2>'+routes+'<img class="qr-code" src="/game/qr?url='+encodeURIComponent(url)+'" alt="Scan to join room '+esc(state.code)+'"><div class="invite-code">Room <b>'+esc(state.code)+'</b></div>'+button('copy','Copy link','secondary')+phoneWarning()+'</section>';
  return join;
}
function hostLobby() {
  const players=seats(), teams=state.mode==='teams';
  const valid=players.length>=2 && (!teams || new Set(players.map(p=>p.team)).size===2);
  const seconds=state.turnSeconds||90;
  return '<section class="panel setup-controls"><div class="mode-picker controls"><strong>Mode</strong>'+
    ['solo','teams'].map(value=>button('mode',value==='solo'?'Free-for-all':'Teams',value===state.mode?'selected':'secondary','data-value="'+value+'" aria-pressed="'+(value===state.mode)+'"')).join('')+
    '<span class="badge">'+state.players.filter(p=>p.seat==null).length+' watching</span>'+button('start','Start debate','primary',valid?'':'disabled')+'</div>'+
    '<div class="mode-picker controls"><strong>Turn length</strong>'+
    [45,90,150].map(v=>button('turnLength',(v<60?v+' sec':Math.round(v/60*10)/10+' min'),seconds===v?'selected':'secondary','data-value="'+v+'" aria-pressed="'+(seconds===v)+'"')).join('')+
    '</div>'+
    (config.verificationReady === false?'<p class="status">Practice room · Speech and turns are on. Add a server API key for fact checks.</p>':'')+
    (teams && !valid?'<p class="status">Seat at least one player on each team to start.</p>':'')+
    '<details class="seat-settings"><summary>Manage seats and theme</summary>'+themePicker('theme')+players.map(p=>'<div class="request-row"><strong>'+visibleName(p)+'</strong>'+
    (teams?button('team','Team '+esc(p.team)+' · switch','secondary','data-target="'+esc(p.id)+'" data-value="'+(p.team==='A'?'B':'A')+'"'):'')+
    button('remove','Remove mic','secondary','data-target="'+esc(p.id)+'"')+'</div>').join('')+(me()?.seat==null&&!me()?.requested?button('request','Request a mic for me','secondary'):'')+'</details></section>';
}
function setupRoom() {
  const phase=state.phase;
  document.body.dataset.phase=phase; document.body.dataset.role=host()?'host':'guest';
  const mobile=compact.matches;
  const header='<header class="topbar room-header"><div class="room-title"><span class="eyebrow">'+
    (phase==='lobby'?'Studio lobby':phase==='ended'?'Debate recap':'On the air')+'</span><h1>'+esc(state.name)+'</h1></div><div class="header-tools controls" id="header-tools"></div></header>';
  const extras='<div id="personal-extras"></div>';
  const controls='<div id="room-controls" class="room-controls"></div>';
  const sheet='<dialog id="room-menu" class="room-sheet" aria-labelledby="menu-title"><div class="sheet-inner"><header><h2 id="menu-title">Room menu</h2>'+button('closeMenu','Close','secondary')+'</header><div id="sheet-tools" class="controls"></div><div id="sheet-invite"></div>'+
    (phase==='live'?controls+extras:'')+'</div></dialog>';
  initView([phase,host(),mobile].join('-'), '<div class="room '+phase+'">'+header+
    '<div id="connection" role="status"></div><div id="player-console" class="mobile-console"></div>'+
    '<div class="room-grid"><div id="stage" class="stage-shell"></div><aside class="room-aside" id="room-aside"></aside></div>'+
    '<div id="front-vote"></div>'+(phase==='live'&&mobile?'':controls+extras)+(mobile?sheet:'')+'</div>');
}
function lobbyConsole() {
  const p=me(); if(!p || (host() && p.seat==null)) return '';
  if(p.seat!=null) return '<div class="panel"><span class="eyebrow">Mic '+(p.seat+1)+'</span><h2>'+visibleName(p)+', you’re seated</h2>'+micTestControls()+'</div>';
  if(p.requested) return '<div class="panel"><h2>Waiting for host</h2><p>You can watch while your mic request is pending.</p>'+button('cancel','Cancel request','secondary')+'</div>';
  return '<div class="panel"><span class="eyebrow">'+visibleName(p)+'</span><h2>You’re watching</h2><p>'+seats().length+' of 4 mics taken</p>'+button('request',seats().length===4?'All mics taken':'Request a mic','primary',seats().length===4?'disabled':'')+'</div>';
}
function canRecord(){return !!(config.localVoice && navigator.mediaDevices?.getUserMedia && window.MediaRecorder && window.isSecureContext);}
function micAvailable(){return canRecord() || (!!recognitionAPI && window.isSecureContext);}
function clipPicker(mode){
  if(!config.localVoice)return '';
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent);
  const accept = ios ? 'audio/*,video/*' : 'audio/*';
  const helper = ios ? 'Choose a Voice Memo or record a short video with sound.' : 'Record a short phrase or select an audio file.';
  return '<div class="clip-picker"><label class="button secondary">Record or choose a clip<input class="clip-input" type="file" accept="'+accept+'" '+(ios?'':'capture')+' data-mode="'+mode+'"></label><small>'+helper+'</small></div>';
}
function micTestControls() {
  const test=button('testMic','Test mic','primary');
  const alternate=button('typed','Use typed turns','secondary')+clipPicker('test');
  return (micAvailable()?'<div class="controls">'+test+'</div><details class="seat-settings"><summary>Other input options</summary>'+alternate+'</details>':alternate)+levelMeter()+'<p id="speech-status" class="status" aria-live="polite"></p>';
}
function levelMeter(){
  return '<label id="input-level" hidden>Mic level <meter min="0" max="1" value="0"></meter></label>';
}
function remaining() { return Math.max(0,Math.ceil(((state?.turn?.endsAt??0)-Date.now()-clockOffset)/1000)); }
function timeLabel() { const s=remaining();return Math.floor(s/60)+':'+String(s%60).padStart(2,'0'); }
function clockTick() {
  if(state?.phase!=='live')return;
  document.querySelectorAll('[data-clock]').forEach(el=>el.textContent=timeLabel());
  document.querySelectorAll('.turn-title').forEach(el=>el.classList.toggle('soon',remaining()<=10));
  if(remaining()<=2 && holdActive && capturePhase==='recording')stopCapture(true);
  if(remaining()===0 && activeCapture?.mode==='turn')stopCapture(false);
  if(state.turn?.player===identity?.id){
    const available=canSpeak();
    app.querySelectorAll('#phrase-form button[type="submit"], [data-action="endTurn"]').forEach(el=>el.disabled=!available || !!voiceRequest);
  }
}
function cleanUrl(value) { try {const u=new URL(value);return ['http:','https:'].includes(u.protocol)?u.href:'';} catch{return '';} }
function receiptHeading(r) {
  return ({checking:'Checking…',empty:'No factual claim',passed:'No phrase submitted',
    audio_failed:'Audio could not be transcribed',unconfigured:'Saved · checker offline',failed:'Check failed'})[r.status] ||
    ({SUPPORTED:'Supported',REFUTED:'Refuted',CONFLICTING:'Conflicting evidence',UNVERIFIED:'Unverified',NO_SOURCES:'No sources'})[r.verdict] || 'Check complete';
}
function receiptCard(r, compactCard=false) {
  if(!r) return '<div class="receipt waiting"><span class="eyebrow">Fact desk</span><h2>Standing by</h2><p>The TV prints after each turn.</p></div>';
  const heading=receiptHeading(r);
  const sourceLinks=(r.sources||[]).map(s=>{const url=cleanUrl(s.url);return url?'<a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer">'+esc(s.title||new URL(url).hostname)+'</a>':'';}).filter(Boolean);
  const sources=sourceLinks.length?'<div class="sources">Source · '+sourceLinks.join(' · ')+'</div>':'';
  const claim=r.claim || '', explanation=r.explanation || '';
  const excerpt=(value,limit)=>value.length>limit?value.slice(0,limit).trimEnd()+'…':value;
  const fold=compactCard && (claim.length>110 || explanation.length>135 || sourceLinks.length>1);
  const full=fold?'<details class="receipt-more"><summary>Full receipt</summary>'+
    (claim.length>110?'<blockquote>'+esc(claim)+'</blockquote>':'')+
    (explanation.length>135?'<p>'+esc(explanation)+'</p>':'')+sources+'</details>':'';
  return '<article class="receipt receipt-paper" data-status="'+esc(r.status)+'"><span class="eyebrow">Fact receipt</span><p class="speaker">'+esc(r.name)+'’s turn</p>'+
    (claim?'<blockquote>'+esc(fold?excerpt(claim,110):claim)+'</blockquote>':'')+'<strong class="verdict">'+esc(heading)+'</strong>'+
    (explanation?'<p>'+esc(fold?excerpt(explanation,135):explanation)+'</p>':'')+(fold?full:sources)+'</article>';
}
function receiptKey(r) {return r ? r.id+'-'+r.status : ''; }
function chooseReceipt() {
  const list=state.receipts || [];
  const current=list.find(r=>r.id===receiptId);
  const unseen=list.filter(r=>!shownReceipts.has(receiptKey(r)));
  let r=current;
  if(!current || (unseen.length && Date.now()-receiptSince>=4800)) {
    r=unseen[0] || list.at(-1);
    if(r){receiptId=r.id;receiptSince=Date.now();}
  }
  if(r)shownReceipts.add(receiptKey(r));
  return r;
}
function liveConsole() {
  const p=me(), active=state.turn?.player===p?.id;
  if(!p || p.seat==null) return '';
  if(!active) return '<div class="panel turn-console"><span class="eyebrow">'+visibleName(p)+' · Mic '+(p.seat+1)+'</span><strong>'+(state.turn?.next===p.id?'You’re up next':'Your mic is waiting')+'</strong></div>';
  const mode = typedOnly ? 'type' : inputMode==='mic' && !micAvailable() ? (config.localVoice?'clip':'type') : inputMode;
  const tabs = [['mic','Mic',micAvailable()],['type','Type',true],['clip','Audio clip',config.localVoice]]
    .filter(item=>item[2]).map(([key,label])=>button('inputMode',label,key===mode?'selected':'','data-value="'+key+'" aria-pressed="'+(key===mode)+'"')).join('');
  const input = mode==='mic' ? button('record','Record phrase','primary talk-button','id="hold" aria-pressed="false"') :
    mode==='clip' ? clipPicker('turn') : '<form id="phrase-form"><label class="sr-only" for="typed-phrase">Your claim</label><textarea id="typed-phrase" maxlength="1200" rows="2" placeholder="Type your phrase">'+esc(typedDraft)+'</textarea><button class="button primary" type="submit">Send phrase</button></form>';
  return '<section class="panel turn-console"><div class="turn-title"><h2>Your turn</h2><time data-clock>'+timeLabel()+'</time></div><div class="input-modes" aria-label="Phrase input">'+tabs+'</div>'+input+
    levelMeter()+'<div class="voice-feedback" aria-live="polite"><p id="speech-status"></p>'+button('retryClip','Retry recording','secondary','id="retry-clip" hidden')+'</div>'+
    '<div class="turn-actions">'+button('discard','Discard last phrase','secondary')+button('endTurn','End turn','secondary')+'</div></section>';
}
function refreshSpeechUI() {
  const el=byId('speech-status');
  if(byId('input-level') && capturePhase!=='recording')byId('input-level').hidden=true;
  if(el){el.textContent=speechHint || (canSpeak() && inputMode==='mic' && !typedOnly && micAvailable()?'Tap once to record. Tap again to send.':'');el.dataset.state=capturePhase;}
  const hold=byId('hold');
  if(hold){
    hold.disabled=!canSpeak() || capturePhase==='sending';
    hold.classList.toggle('holding', capturePhase==='recording');
    hold.setAttribute('aria-pressed',String(!!activeCapture && capturePhase!=='sending'));
    hold.textContent= capturePhase==='sending'?'Sending…':activeCapture ? (capturePhase==='permission'?'Cancel mic request':'Stop & send'):'Record phrase';
  }
  const discard=app.querySelector('[data-action="discard"]');
  if(discard)discard.disabled=!lastPhrase||!canSpeak() || !!voiceRequest;
  const test=app.querySelector('[data-action="testMic"]');
  if(test){test.disabled=capturePhase==='sending';test.textContent=activeCapture?.mode==='test'?'Stop mic test':'Test mic';}
  if(byId('retry-clip'))byId('retry-clip').hidden=!lastClip || !canSpeak() || !!voiceRequest;
  app.querySelectorAll('[data-action=inputMode]').forEach(btn=>btn.disabled=!!activeCapture || !!voiceRequest);
}

function voteBox(){
  const p=me();if(!p || p.seat!=null || state.phase!=='live')return '';
  return '<section class="panel vote-panel"><h3>Whose argument persuaded you?</h3><div class="controls">'+seats().map(s=>button('vote',visibleName(s),p.vote===s.id?'selected':'secondary','aria-pressed="'+(p.vote===s.id)+'" data-target="'+esc(s.id)+'"')).join('')+'</div></section>';
}
function scores(){
  return '<section class="panel"><h3>Fact points</h3>'+seats().map(p=>'<div class="request-row"><strong>'+visibleName(p)+'</strong><span>'+p.points+' pts'+(state.mode==='teams'?' · Team '+esc(p.team):'')+'</span></div>').join('')+
    (state.mode==='teams'?'<p>'+['A','B'].map(t=>'Team '+t+' · '+seats().filter(p=>p.team===t).reduce((n,p)=>n+p.points,0)+' pts').join(' &nbsp; / &nbsp; ')+'</p>':'')+'</section>';
}
function recapScores(){
  const players=seats();
  const rows=players.map(p=>'<tr><th scope="row">'+visibleName(p)+(state.mode==='teams'?' <small>· '+esc(p.team)+'</small>':'')+'</th><td>'+p.points+'</td><td>'+state.players.filter(v=>v.vote===p.id).length+'</td></tr>').join('');
  const teams=state.mode==='teams'?'<p class="quiet">'+['A','B'].map(t=>'Team '+t+' · '+players.filter(p=>p.team===t).reduce((n,p)=>n+p.points,0)+' pts').join(' &nbsp; / &nbsp; ')+'</p>':'';
  return '<section class="results"><h2>Room results</h2><table><thead><tr><th>Debater</th><th>Fact points</th><th>Audience votes</th></tr></thead><tbody>'+rows+'</tbody></table>'+teams+'</section>';
}
function endControls() {
  const p=me(), players=seats();
  return '<div class="controls">'+(p?.seat!=null?button('endVote',p.endVote?'Keep debating':'Ready to wrap up',p.endVote?'selected':'secondary'):'')+'<span class="status">'+players.filter(s=>s.endVote).length+' / '+players.length+' ready to wrap up</span>'+
    (host()?button('confirmEnd','End room','secondary'):'')+'</div>';
}
function renderHistory(){
  const history=[...state.receipts].reverse();
  const entries=history.filter(r=>r.status!=='passed');
  const skipped=history.length-entries.length;
  const rows=entries.slice(0,historyLimit).map(r=>'<details class="log-row" data-receipt="'+esc(r.id)+'"><summary><span class="log-who">'+esc(r.name)+'</span><strong>'+esc(r.claim || receiptHeading(r))+'</strong><small>'+esc(receiptHeading(r))+'</small></summary>'+receiptCard(r)+'</details>').join('');
  return '<section class="panel history"><h2>Fact receipts <small>'+entries.length+'</small></h2>'+rows+
    (entries.length>historyLimit?button('moreReceipts','Show more','secondary'):'')+
    (skipped?'<p class="quiet">'+skipped+' '+(skipped===1?'turn':'turns')+' with no phrase submitted.</p>':'')+
    (!history.length?'<p class="quiet">No receipts yet.</p>':'')+'</section>';
}
function draw() {
  if(!state||!me()) return;
  setupRoom();
  replace('connection',offline?'<div class="status">Reconnecting to the room…</div>':'');
  const fullscreen = host() && document.fullscreenEnabled ? button('fullscreen',document.fullscreenElement?'Exit full screen':'Full screen','secondary') : '';
  const mobile=compact.matches;
  const tools=fullscreen+soundButton();
  const indicateSpeaker=state.phase==='live' && (!mobile || state.turn?.player!==identity.id);
  const speaking=indicateSpeaker?'<div class="badge">'+visibleName(state.players.find(p=>p.id===state.turn?.player))+' <time data-clock>'+timeLabel()+'</time></div>':'';
  const menuButton=button('menu','<i aria-hidden="true"></i>','menu-trigger','aria-label="Room menu" aria-haspopup="dialog"');
  replace('header-tools',speaking+(mobile?menuButton:tools),[mobile,state.phase,state.turn?.id,tools].join('-'));
  if(mobile){
    replace('sheet-tools',tools);
    replace('sheet-invite',state.phase==='lobby'?lobbyAside():'');
  }
  let receipt;
  if(state.phase==='lobby') {
    replace('player-console',lobbyConsole());
    replace('room-aside',mobile ? (host()?requestPanel():'') : lobbyAside()+(host()?requestPanel():''));
    replace('room-controls',(mobile && host()?button('menu','Invite players','secondary'):'')+(host()?hostLobby():''));
  } else if(state.phase==='live') {
    replace('player-console',liveConsole(),[identity.id,state.turn?.id,typedOnly,inputMode,config.localVoice].join('-'));
    // A checking receipt used to be replaced by the next one ~5 s later, so a fact
    // disappeared before it was verified. Keep the last three, newest first.
    const stack=(state.receipts||[]).slice(-3).reverse();
    receipt=stack[0];
    replace('room-aside', stack.length
      ? stack.map((r,idx)=>'<div class="receipt-board'+(idx?' older':'')+(r.status==='checking'?' checking':'')+'">'+receiptCard(r,mobile)+'</div>').join('')
      : '<div class="receipt-board">'+receiptCard(null,mobile)+'</div>',
      stack.map(receiptKey).join('|')||'empty');
    replace('room-controls',endControls()+button('history',showFullHistory?'Hide receipts':'All receipts','secondary')+(showFullHistory?renderHistory():''));
    replace('personal-extras',(mobile?'':voteBox())+scores());
    replace('front-vote',mobile?voteBox():'');
  } else {
    replace('player-console','');
    replace('room-aside',recapScores());
    replace('room-controls',renderHistory()+'<a class="button primary" href="/">Back to main menu</a>');
  }
  const players=Array(4).fill(null);
  for(const p of seats()) players[p.seat]={...p,team:state.mode==='teams'?p.team:null,connected:p.online};
  renderStage(byId('stage'),{phase:state.phase,seats:players,currentId:state.turn?.player,speaking:state.phase==='live',checking:receipt?.status==='checking',receiptKey:receipt?.status==='checking'?null:receiptKey(receipt)||null});
  refreshSpeechUI(); clockTick();
}
function phraseId() {
  if(window.crypto?.randomUUID) return crypto.randomUUID();
  return Date.now().toString(36)+'-'+Math.random().toString(36).slice(2);
}
function recordPhrase(text, turnId=state?.turn?.id) {
  const clean=text.trim();
  if(!clean || !canSpeak() || state.turn.id!==turnId)return Promise.resolve(false);
  const id=phraseId();
  const job=sendOrder.then(async()=>{
    if(!canSpeak() || state.turn.id!==turnId) return false;
    await act('phrase',{value:clean.slice(0,1200),turn:turnId,phraseId:id});
    if(state.turn?.id===turnId) {lastPhrase=id; speechHint='Sent · '+clean;refreshSpeechUI();}
    return true;
  });
  sendOrder=job.catch(err=>{announce(err.message);return false;});
  return sendOrder;
}
function setSpeechHint(text){speechHint=text;refreshSpeechUI();}
function toggleMenu(open){
  const sheet=byId('room-menu');
  if(!sheet)return;
  if(open && !sheet.open)sheet.showModal();
  if(!open && sheet.open)sheet.close();
}
compact.addEventListener('change',()=>{if(state)draw();});
async function uploadVoice(blob,mode,turn,clip=phraseId()){
  if(blob.size>20*1024*1024)throw new Error('Choose a shorter clip under 20 MB.');
  if(mode==='turn' && (turn!==state.turn?.id || remaining()===0))throw new Error('This turn has ended.');
  if(voiceRequest)throw new Error('Wait for the previous recording to finish.');
  capturePhase='sending';
  setSpeechHint('Sending audio for transcription…');
  const send = async()=>{
    const query=mode==='turn'?'?'+new URLSearchParams({turn,clip}):'';
    const response=await fetch('/game/'+encodeURIComponent(roomCode)+'/voice'+query,{
      method:'POST',body:blob,headers:{Authorization:'Bearer '+identity.token}
    });
    const result=await response.json();
    if(!response.ok){
      const error=new Error(result.detail || 'Could not transcribe this clip.');
      error.status=response.status;
      throw error;
    }
    if(mode==='test' && state.phase==='lobby'){
      setSpeechHint('Mic heard: “'+result.text+'”');
    } else if(mode==='turn' && state.turn?.id===turn){
      lastPhrase=result.phraseId;setSpeechHint('Sent · '+result.text);await refresh();
    }
    lastClip=null;
  };
  voiceRequest=send();
  try{await voiceRequest;}catch(err){
    if(mode==='turn' && turn===state.turn?.id && (!err.status || [408,409,429].includes(err.status) || err.status>=500)){
      lastClip={blob,turn,clip};
      if(!err.status)throw new Error('Connection interrupted. Retry this recording when you reconnect.');
    }
    throw err;
  }finally{voiceRequest=null;capturePhase='idle';refreshSpeechUI();}
}
app.addEventListener('change',async e=>{
  if(!e.target.matches('.clip-input'))return;
  const file=e.target.files?.[0], mode=e.target.dataset.mode, turn=state.turn?.id;
  e.target.value='';
  if(!file)return;
  try {await uploadVoice(file,mode,turn);} catch(err){setSpeechHint(err.message);announce(err.message);}
});
function stopCapture(keepFinal) {
  const active=activeCapture;
  if(!active)return;
  holdActive=false;
  if(!keepFinal){active.closed=true;activeCapture=null;capturePhase='idle';}
  try {if(keepFinal)active.rec.stop();else active.rec.abort();}catch{ /* already stopped */ }
  refreshSpeechUI();
}
function startCapture(mode) {
  if (!micAvailable()) {announce('Use typed turns on this device.');return;}
  if(activeCapture?.mode===mode){
    if(capturePhase==='permission'){stopCapture(false);capturePhase='idle';setSpeechHint('Mic request cancelled.');}
    else stopCapture(true);
    return;
  }
  if(activeCapture || voiceRequest || (mode==='turn'&&!canSpeak()))return;
  const turn = state.turn?.id;
  const report=text=>{
    if(activeCapture!==context)return;
    if(text.startsWith('Recording'))capturePhase='recording';
    setSpeechHint(text);
  };
  const rec = canRecord() ? new ClipMic(async blob=>{
    await uploadVoice(blob,mode,turn);
    context.saved=true;
  }, report, level=>{
    const meter=byId('input-level');
    if(!meter || context!==activeCapture)return;
    meter.hidden=level===null;
    if(level!==null)meter.querySelector('meter').value=level;
  }) : new recognitionAPI();
  const context={rec,mode,closed:false,turn,saved:false};
  activeCapture=context; rec.continuous=mode==='turn';rec.interimResults=true;rec.lang='en-US';
  holdActive=mode==='turn';capturePhase=rec instanceof ClipMic?'permission':'recording';
  speechHint=mode==='test'?'Say a sentence, then tap Stop mic test.':'Listening…';refreshSpeechUI();
  rec.onresult = event=>{
    if(context.closed || activeCapture!==context)return;
    let interim='';
    for(let i=event.resultIndex;i<event.results.length;i++){
      const text=event.results[i][0].transcript.trim();
      if(event.results[i].isFinal){
        if(mode==='test'){speechHint='Mic heard: “'+text+'”';stopCapture(true);}
        else {recordPhrase(text,turn).then(saved=>{if(saved)context.saved=true;});}
      } else {interim+=text+' ';}
    }
    if(interim.trim())speechHint=interim;
    refreshSpeechUI();
  };
  rec.onerror = e=>{
    if(context.closed || activeCapture!==context)return;
    holdActive=false;
    speechHint= e.error==='not-allowed' ? 'Microphone permission was denied. Allow it in browser settings or type your turn.' :
      e.error==='no-speech'?'No speech detected. Hold the phone closer and try again.':
      'Speech recognition is unavailable. You can type your turn.';
    refreshSpeechUI();
  };
  rec.onend = ()=>{
    if(activeCapture===context){activeCapture=null;holdActive=false;capturePhase='idle';refreshSpeechUI();}
  };
  try{rec.start();}catch{activeCapture=null;holdActive=false;speechHint='Could not start voice capture. You can type your turn.';refreshSpeechUI();}
}
async function finishTurn() {
  const id=state?.turn?.id;
  if(!canSpeak())return;
  if(voiceRequest)return;
  const field=byId('typed-phrase');
  if(field?.value.trim()){
    if(!await recordPhrase(field.value,id))return;
    field.value='';typedDraft='';lastClip=null;
  }
  if(lastClip){announce('Retry your recording or send a typed phrase before ending the turn.');return;}
  // Both MediaRecorder and speech recognition can deliver a final result after stop().
  const rec=activeCapture;
  if(rec?.mode==='turn') {
    if(capturePhase==='permission'){setSpeechHint('Allow microphone access or cancel the request first.');return;}
    const settled=new Promise(resolve=>{
      const timeout=setTimeout(()=>resolve(false), rec.rec instanceof ClipMic ? 20000 : 2500);
      rec.rec.addEventListener('end',()=>{clearTimeout(timeout);resolve(true);},{once:true});
    });
    stopCapture(true);
    if(!await settled){announce('Still waiting for your recording. The room clock is running.');return;}
    await sendOrder;
    if(!rec.saved){announce('No phrase was saved. Record again, type, or end the turn to pass.');return;}
  }
  await sendOrder;
  if(canSpeak() && state.turn.id===id)await act('endTurn',{turn:id});
}
// A permission dialog can outlast the initial touch. Recording is tap-to-start
// and tap-to-send, so releasing that first touch cannot end an empty clip.
document.addEventListener('visibilitychange',()=>{
  if(document.hidden && capturePhase==='recording')stopCapture(true);
  else if(!document.hidden && identity)refresh();
});
app.addEventListener('input',e=>{if(e.target.id==='typed-phrase')typedDraft=e.target.value;});
app.addEventListener('submit',async e=>{
  e.preventDefault();
  if(busy)return;
  const form=e.target;
  try{
    busy=true;
    if(form.id==='entry-form'){
      const data=new FormData(form);
      if(menuMode==='join'){const value=String(data.get('code')).trim().toUpperCase();if(!/^[A-Z0-9]{6}$/.test(value))throw new Error('Enter the six-character room code.');location.assign('/room/'+value);}
      else await enter('/game/create',{name:String(data.get('room')).trim(),owner:String(data.get('name')).trim(),theme});
    }else if(form.id==='join-form'){
      await enter('/game/'+encodeURIComponent(roomCode)+'/join',{name:String(new FormData(form).get('name')).trim()});
    }else if(form.id==='phrase-form'){
      const field=byId('typed-phrase'),value=field.value;
      if(!value.trim()){field.focus();return;}
      if(await recordPhrase(value) && field.value===value){field.value='';typedDraft='';lastClip=null;}
    }
  }catch(err){announce(err.message);}
  finally{busy=false;}
});
app.addEventListener('click', async e=>{
  const btn=e.target.closest('[data-action]'); if(!btn || btn.disabled)return;
  const {action,value,target}=btn.dataset;
  if(action==='record'){startCapture('turn');return;}
  if(action==='inputMode'){inputMode=value;typedOnly=value==='type';draw();return;}
  if(action==='retryClip' && lastClip){try{await uploadVoice(lastClip.blob,'turn',lastClip.turn,lastClip.clip);}catch(err){setSpeechHint(err.message);}return;}
  if(action==='menu' || action==='closeMenu'){toggleMenu(action==='menu');return;}
  if(action==='moreReceipts'){historyLimit+=5;draw();return;}
  if(action==='invitePath'){invitePath=value;draw();return;}
  if(action==='sound'){window.DebateStage?.toggleSound();state?draw():home();return;}
  if(action==='createTab'||action==='joinTab'){menuMode=action==='createTab'?'create':'join';home();return;}
  if(action==='pickTheme'){setTheme(value);setCached('miccheck.theme',value);home();return;}
  if(action==='fullscreen'){
    try { if(document.fullscreenElement)await document.exitFullscreen(); else await document.documentElement.requestFullscreen(); }
    catch { announce('Full screen is unavailable in this browser.'); }
    return;
  }
  if(action==='history'){showFullHistory=!showFullHistory;draw();return;}
  if(action==='testMic'){typedOnly=false;startCapture('test');return;}
  if(action==='typed'){stopCapture(false);typedOnly=true;speechHint='Typed turns selected.';draw();return;}
  if(action==='copy'){
    const url=inviteUrl();
    try{await navigator.clipboard.writeText(url);announce('Room link copied.');}catch{window.prompt('Copy this room link',url);}
    return;
  }
  if(action==='confirmEnd'){toggleMenu(false);if(!dialog.open){dialog.returnValue='cancel';dialog.showModal();}return;}
  if(busy)return;
  busy=true;
  try{
    if(action==='discard'){
      await sendOrder;
      if(lastPhrase && canSpeak()){await act('discard',{turn:state.turn.id,phraseId:lastPhrase});speechHint='Last phrase discarded.';refreshSpeechUI();}
    }else if(action==='endTurn'){await finishTurn();}
    else{
      const args={};
      if(value!==undefined)args.value=value;
      if(target!==undefined)args.target=target;
      if(action==='endVote')args.value=me().endVote?'off':'on';
      await act(action,args);
    }
  }catch(err){announce(err.message);}
  finally{busy=false;}
});
document.addEventListener('fullscreenchange',()=>{if(state)draw();});
dialog.addEventListener('close',async()=>{
  if(dialog.returnValue==='confirm' && state?.phase==='live' && host()){try{await act('forceEnd');}catch(err){announce(err.message);}}
});
async function boot(){
  const updateConfig=()=>api('/game/config').then(next=>{config=next;if(state)draw();}).catch(()=>{});
  const configured=updateConfig();
  if(roomCode)setInterval(()=>{if(state?.phase==='lobby')updateConfig();},15000);
  setTheme(getCached('miccheck.theme','studio')==='vhs'?'vhs':'studio');
  if(!roomCode){await configured;if(config.guestGateway)menuMode='join';home();return;}
  try{identity=JSON.parse(getCached(storageKey(),'null'));}catch{identity=null;}
  if(identity?.token){
    initView('loading','<div class="panel status">Connecting to the room…</div>');
    await refresh();
  } else {identity=null;joinScreen();}
  setInterval(refresh,1000);
  setInterval(clockTick,250);
  await configured;
}
boot();
