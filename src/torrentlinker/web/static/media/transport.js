"use strict";
const $ = id => document.getElementById(id);
const state = {view:"media", clientId:"default", setup:{}};
let language="en", panelRequest, environment={}, environmentVersion=0, loadedEnvironment="", pendingEnvironment="";
const say=(en,fr)=>language==="fr"?fr:en;
function element(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node}
function button(text,callback,cls){const node=element("button",text,cls);node.type="button";node.onclick=()=>guard(callback,node);return node}
const toast=(text,kind="ok")=>TLToast.show(text,kind);
// An action started by a button keeps that button busy until it ends.
async function guard(fn,node){node ??= TLToast.trigger(); if(node)return TLToast.press(node,fn);try{return await fn()}catch(error){TLToast.error(error)}}
const api=(path,body,method)=>panelRequest(path,{body,method:method||(body===undefined?"GET":"POST")});
const host=(action,values={})=>panelRequest("host",{action,values});
const navigate=()=>host("settings");
function rememberTab(){}
const mediaViewsByKind={video:["recent","continue","films","series","rated","unwatched","all","tracker"],music:["albums","artists","tracks","check","tracker"]};
const prefs=new Map();
window.mediaHostPreferences={getItem:key=>prefs.get(key),setItem:(key,value)=>{prefs.set(key,value);if(panelRequest)guard(()=>panelRequest("preferences",key==="tl-media-horizon"?{horizon:value}:{layout:value}))}};
const artCache=new Map();
const artPending=[];let artActive=0;
// The Web's posters are plain lazy images of the artwork URL, sized for where they sit; the desktop's
// page may not load images, so its posters cross the bridge as data URLs, four at a time.
function mediaImage(image,row,size="grid"){
  image.dataset.artId=row.id;
  image.dataset.artClient=state.clientId;
  image.dataset.artSize=size;
  if(environment.mode==="web"){
    // A library row carries its versioned URL; a tracker suggestion only a flag. Relative to the shell, not this frame.
    const link=row.artwork_url.startsWith("api/")?row.artwork_url:`api/media/items/${encodeURIComponent(row.id)}/artwork?client_id=${encodeURIComponent(state.clientId)}`;
    const url=new URL(link,environment.app_base);url.searchParams.set("size",size);
    image.loading="lazy";image.decoding="async";image.src=url.href;return;
  }
  // Cache and bound owner-side image requests; observers fetch only visible posters.
  artObserver.observe(image);
}
const artObserver=new IntersectionObserver(entries=>{
  for(const entry of entries){if(!entry.isIntersecting)continue;artObserver.unobserve(entry.target);artPending.push(entry.target)}
  pumpArt();
},{rootMargin:"300px"});
function pumpArt(){
  while(artActive<4&&artPending.length){const image=artPending.shift();if(!image.isConnected)continue;
    const key=`${image.dataset.artClient}/${image.dataset.artId}/${image.dataset.artSize}`;
    artActive++;
    const request=artCache.get(key)||api(`media/items/${encodeURIComponent(image.dataset.artId)}/artwork?client_id=${encodeURIComponent(image.dataset.artClient)}&size=${image.dataset.artSize}`);
    artCache.set(key,request);if(artCache.size>120)artCache.delete(artCache.keys().next().value);
    Promise.resolve(request).then(result=>{if(image.isConnected)image.src=result.data_url}).catch(()=>{artCache.delete(key);image.dispatchEvent(new Event("error"))}).finally(()=>{artActive--;pumpArt()});
  }
}
function translate(){
  for(const node of document.querySelectorAll("[data-aria-en]"))node.setAttribute("aria-label",say(node.dataset.ariaEn,node.dataset.ariaFr));
  for(const node of document.querySelectorAll("[data-en][data-fr]"))node.textContent=say(node.dataset.en,node.dataset.fr);
  for(const [id,en,fr] of [["media-toolbar-refresh","Refresh library","Actualiser la médiathèque"],["media-toolbar-chat","Assistant","Assistant"]]){const node=$(id);node.title=say(en,fr);node.setAttribute("aria-label",node.title)}
  for(const node of document.querySelectorAll("[data-adult]"))node.hidden=!state.setup.adult_content;
}
window.addEventListener("media-environment",event=>{
  environment=event.detail;
  if(panelRequest)guard(applyEnvironment);
});
let appliedNavigationRevision;
async function applyEnvironment(){
  const env=environment;
  language=env.language||"en";state.clientId=env.client_id||"default";state.view=env.active?"media":"";
  // A Member's Médias has none of the Owner's tools: no library refresh, no Assistant (#138
  // declares its route) and no tracker download: they ask instead (requests.js).
  if (env.owner === false) $("media-processors").hidden = true;
  // The Web's Musique has its own pages (music-pages.js); the desktop keeps its three lists.
  if (env.mode === "web") mediaViewsByKind.music = ["home", ...MUSIC_VIEWS.slice(1), "check", "tracker"];
  $("media-live-players").hidden = env.mode !== "web" || !!env.viewer;
  $("media-live-players").onclick = () => guard(() => host("live-players"));
  state.setup={adult_content:!!env.adult_content,owner:env.owner!==false,permissions:env.permissions||[],web:env.mode==="web",viewer:!!env.viewer,asks:!!env.asks,members:!!env.members};
  if(typeof noticesApply==="function")noticesApply();
  // requests.js is the Web's alone: the desktop stays the Owner's.
  if(typeof requestsWatch==="function"){requestsWatch();if(requestsShown()&&!requests.loaded)guard(()=>requestsLoad());if(typeof householdLoad==="function")guard(householdLoad)}
  for(const id of ["media-toolbar-refresh","media-refresh","media-toolbar-chat"])$(id).hidden=!state.setup.owner;
  for(const node of document.querySelectorAll("[data-view=setup]"))node.hidden=!state.setup.owner;
  document.documentElement.lang=language;document.documentElement.dataset.theme=env.theme||"dark";
  document.documentElement.style.setProperty("--media-player-clearance",`${Math.max(0,Math.min(innerHeight,Number(env.player_clearance)||0))}px`);
  const center=$("media-center-mode");
  center.setAttribute("aria-pressed",String(!!env.center_mode));
  center.title=env.center_mode?say("Return to TorrentLinker","Revenir à TorrentLinker"):say("Media Center mode","Mode Media Center");
  center.setAttribute("aria-label",center.title);
  $("media-toolbar-chat").setAttribute("aria-pressed",String(!!env.chat_open));
  // The target client lives here since Media hides the page header.
  const client=$("media-client"),clients=env.clients||[];
  if(client.dataset.signature!==JSON.stringify(clients)){client.replaceChildren(...clients.map(row=>new Option(row.name,row.id)));client.dataset.signature=JSON.stringify(clients)}
  client.value=env.client_id||"";client.disabled=!!env.client_busy;client.hidden=!clients.length;
  mediaQueueLabel();
  if(!env.active)return;
  const key=JSON.stringify([env.client_id,env.language,env.adult_content,env.revision,env.navigation?.revision]);
  if(loadedEnvironment===key||pendingEnvironment===key)return;
  const version=++environmentVersion;
  pendingEnvironment=key;media.request++;
  // Only a host navigation can select a web panel view. A scan or player refresh can
  // arrive before the host has received the panel's latest selection.
  if (env.mode === "web" && env.navigation && env.navigation.revision !== appliedNavigationRevision) {
    appliedNavigationRevision = env.navigation.revision;
    // Coming back to Musique finds the album, artist, genre or playlist it was left on.
    if (env.navigation.kind !== media.kind || env.navigation.view !== MUSIC_INSIDE[media.view]) media.view = env.navigation.view;
    media.kind = env.navigation.kind;
    media.gridMode = false;
    media.films = null;
  }
  try {
    const preferences=await panelRequest("preferences",{});
    if(version!==environmentVersion)return;
    media.layout=mediaLayoutValue(preferences.layout);media.horizon=mediaHorizonValue(preferences.horizon);
    if(!env.navigation&&mediaViewsByKind[env.kind]&&(env.kind!==media.kind||env.view&&env.view!==MUSIC_INSIDE[media.view])){media.kind=env.kind;media.view=mediaViewsByKind[env.kind].includes(env.view)||env.view==="adult"&&state.setup.adult_content?env.view:mediaViewsByKind[env.kind][0]}
    translate();mediaViews();$("view-media").inert=false;
    await loadMedia();
    if(version===environmentVersion)loadedEnvironment=key;
  } finally {
    if(version===environmentVersion)pendingEnvironment="";
  }
}

