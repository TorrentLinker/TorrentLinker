"use strict";
// The host owns source changes; the shared view only sends source-bound commands.
const mediaStreams = new WeakMap();
const mediaPlaybackFacts = new Map();
let mediaQuality = "original", mediaAudioChoice = 0, mediaSwitching = false;
// The last quality chosen on this device opens the next film; failing that, the best allowed one.
const mediaQualityKey = "torrentlinker.quality";
let mediaQualityChosen = "";
try { mediaQualityChosen = localStorage.getItem(mediaQualityKey) || ""; } catch { /* nothing remembered */ }
function mediaQualityRemember(quality) {
  mediaQualityChosen = quality;
  try { localStorage.setItem(mediaQualityKey, quality); } catch { /* not remembered */ }
}
// What this device decodes, probed once per browser version, and what playing taught it since:
// a probe can say yes to what the device then fails to show (HEVC without the hardware, Matroska
// "maybe"), so a failure is remembered for files made the same way.
const mediaDecodeKey = "torrentlinker.decode", mediaDecodeVersion = 2;
const mediaDecodeForget = 30 * 86400 * 1000; // a failure is tried again after a month
const mediaDecodeTypes = {
  video: {
    h264: 'video/mp4; codecs="avc1.640028"', h264_10: 'video/mp4; codecs="avc1.6E0028"',
    hevc: 'video/mp4; codecs="hvc1.1.6.L150.90"', hevc_10: 'video/mp4; codecs="hvc1.2.4.L150.90"',
    av1: 'video/mp4; codecs="av01.0.08M.08"', av1_10: 'video/mp4; codecs="av01.0.08M.10"',
    vp9: 'video/webm; codecs="vp09.00.40.08"', vp9_10: 'video/mp4; codecs="vp09.02.40.10"', vp8: 'video/webm; codecs="vp8"',
  },
  audio: {
    aac: 'audio/mp4; codecs="mp4a.40.2"', mp3: "audio/mpeg", ac3: 'audio/mp4; codecs="ac-3"',
    eac3: 'audio/mp4; codecs="ec-3"', opus: 'audio/webm; codecs="opus"', vorbis: 'audio/webm; codecs="vorbis"',
    flac: "audio/flac",
  },
  container: {mp4: "video/mp4", matroska: "video/x-matroska", webm: "video/webm", ogg: "video/ogg"},
};
let mediaDecode = null;
function mediaDecodeSave() {
  try { localStorage.setItem(mediaDecodeKey, JSON.stringify(mediaDecode)); } catch { /* probed again next time */ }
}
function mediaDecodeProfile() {
  const agent = globalThis.navigator?.userAgent || "";
  if (mediaDecode?.agent === agent) return mediaDecode;
  try { mediaDecode = JSON.parse(localStorage.getItem(mediaDecodeKey) || "null"); } catch { mediaDecode = null; }
  if (mediaDecode?.version === mediaDecodeVersion && mediaDecode.agent === agent) return mediaDecode;
  const probe = document.createElement("video");
  const plays = type => probe.canPlayType(type) !== "" || mediaStreamReads(type);
  mediaDecode = {version: mediaDecodeVersion, agent, learned: {}};
  for (const [kind, types] of Object.entries(mediaDecodeTypes))
    mediaDecode[kind] = Object.fromEntries(Object.entries(types).map(([name, type]) => [name, plays(type)]));
  mediaDecodeSave();
  mediaDecodeRefine(mediaDecode);
  return mediaDecode;
}
// A picture the browser names but cannot decode at 1080p (no hardware for it) is a no.
async function mediaDecodeRefine(profile) {
  if (!globalThis.navigator?.mediaCapabilities) return;
  for (const [name, type] of Object.entries(mediaDecodeTypes.video)) {
    if (!profile.video[name]) continue;
    try {
      const info = await navigator.mediaCapabilities.decodingInfo({type: "file", video: {contentType: type, width: 1920, height: 1080, bitrate: 8000000, framerate: 24}});
      if (!info.supported) profile.video[name] = false;
    } catch { /* the probe stands */ }
  }
  if (mediaDecode === profile) mediaDecodeSave();
}
function mediaPictureName(facts) {
  return facts?.video_codec ? `${facts.video_codec}${(facts.bit_depth || 8) > 8 ? "_10" : ""}` : "";
}
// How a file is made, as far as playing it is concerned: what a success or failure is remembered by.
function mediaDecodeSignature(facts, quality) {
  if (quality === "sound") return `sound:${mediaPictureName(facts)}`;
  return `original:${facts?.container || ""}/${mediaPictureName(facts)}/${facts?.audio?.[mediaAudioChoice]?.codec || ""}`;
}
function mediaDecodeLearned(facts, quality) {
  const found = mediaDecodeProfile().learned[mediaDecodeSignature(facts, quality)];
  if (!found || (!found.ok && Date.now() - found.at > mediaDecodeForget)) return undefined;
  return found.ok;
}
// Only what the device decodes as it is is learned: a picture with converted sound or an original.
function mediaDecodeLearn(facts, quality, ok) {
  if (!facts?.video_codec || !["original", "sound"].includes(quality)) return;
  const profile = mediaDecodeProfile();
  profile.learned[mediaDecodeSignature(facts, quality)] = {ok, at: Date.now()};
  mediaDecodeSave();
}
// Whether this device plays a sound codec as FFprobe names it. An unknown one is tried as it is:
// a failure still falls back.
function mediaSoundPlayable(codec) {
  const known = mediaDecodeProfile().audio[codec];
  if (known !== undefined) return known;
  return !["dts", "truehd", "mlp"].includes(codec) && !String(codec).startsWith("pcm_");
}
// Whether this device shows the picture as it is; an unknown codec (MPEG-2, VC-1…) is converted.
function mediaPicturePlayable(facts) {
  if (!facts?.video_codec) return true;
  return Boolean(mediaDecodeProfile().video[mediaPictureName(facts)]);
}
function mediaContainerPlayable(facts) {
  if (!facts?.container) return true;
  return Boolean(mediaDecodeProfile().container[facts.container]);
}
// The picture is copied when this browser reads it as a stream, else the whole film is converted.
function mediaPictureCopies(facts) {
  if (!facts?.sound || !mediaPicturePlayable(facts)) return false;
  const learned = mediaDecodeLearned(facts, "sound");
  if (learned !== undefined) return learned;
  return facts.video_codec !== "hevc" || mediaStreamReads(mediaStreamType(facts, "sound"));
}
function mediaQualityStart(facts) {
  const allowed = facts?.qualities || ["original"];
  const chosen = allowed.includes(mediaQualityChosen) ? mediaQualityChosen : allowed.includes("original") ? "original" : allowed[allowed.length - 1] || "original";
  if (chosen !== "original" || !facts?.available) return chosen;
  // The original plays when this device decodes all of it and never failed on a file made the same way.
  const sound = facts.audio?.[mediaAudioChoice]?.codec;
  const learned = mediaDecodeLearned(facts, "original");
  const whole = learned ?? (mediaContainerPlayable(facts) && (!sound || mediaSoundPlayable(sound)));
  if (mediaPicturePlayable(facts) && whole) return "original";
  // A picture it shows is kept; only the sound (and the container) is converted.
  if (mediaPictureCopies(facts)) return "sound";
  return "source";
}
// Whether a quality is a conversion these facts offer: a preset, the film's own resolution, or its
// picture with converted sound.
function mediaQualityConverted(facts, quality) {
  if (quality === "source") return Boolean(facts?.available);
  if (quality === "sound") return Boolean(facts?.sound);
  return quality !== "original" && (facts?.qualities || []).includes(quality);
}
// The stream type the browser is given: a copied HEVC picture, else the H.264 every conversion makes.
function mediaStreamType(facts, quality) {
  if (quality === "sound" && facts?.video_codec === "hevc") return `video/mp4; codecs="hvc1.${(facts.bit_depth || 8) > 8 ? "2.4" : "1.6"}.L150.90,mp4a.40.2"`;
  return `video/mp4; codecs="avc1.${(facts?.height || 0) > 1080 ? "640033" : "640028"},mp4a.40.2"`;
}
function mediaStreamSource(type) {
  return [globalThis.MediaSource, globalThis.ManagedMediaSource]
    .find(source => source?.isTypeSupported(type));
}
function mediaStreamReads(type) { return Boolean(mediaStreamSource(type)); }
// The best transcoded quality strictly below `than`: below the film's own height for "source",
// below everything for the original.
// What to try when the current source cannot play: nothing while a switch is under way (it reports
// its own failure).
// The resolution is never lowered by itself: an original that cannot play keeps its picture with
// converted sound, else is converted at its own resolution (only a Member's limit lowers that).
// A conversion that fails is reported, not replaced by a smaller one.
function mediaQualityFallback(facts, current, switching) {
  if (switching) return "";
  if (current === "original" && mediaPictureCopies(facts)) return "sound";
  if (["original", "sound"].includes(current) && facts?.available) return "source";
  return "";
}
// An original playing without sound (a codec the browser opens but cannot decode raises no
// error) is switched to its picture with converted sound, or else converted whole.
function mediaSilentSwitch(player, facts) {
  if (player.paused || player.dataset.streamOffset || !facts?.audio?.length) return "";
  const silent = player.webkitAudioDecodedByteCount === 0 || player.mozHasAudio === false;
  if (!silent) return "";
  return facts.sound ? "sound" : facts.available ? "source" : "";
}
function mediaFilmPosition(player) { return (player.currentTime || 0) + Number(player.dataset.streamOffset || 0); }
function mediaFilmDuration(player) {
  return player.dataset.streamOffset ? Number(mediaItems.get(player.dataset.mediaId)?.duration || mediaPlaybackFacts.get(player.dataset.mediaId)?.duration || 0) : (Number.isFinite(player.duration) && player.duration > 0 ? player.duration : Number(mediaItems.get(player.dataset.mediaId)?.duration || mediaPlaybackFacts.get(player.dataset.mediaId)?.duration || 0));
}
async function mediaStreamStop(player) {
  const stream = mediaStreams.get(player);
  if (!stream) return;
  mediaStreams.delete(player); stream.abort.abort();
  $("media-stream-wait").hidden = true;
  if (stream.objectURL) URL.revokeObjectURL(stream.objectURL);
  if (stream.remotePlayback !== undefined) player.disableRemotePlayback = stream.remotePlayback;
  await api(stream.cancel, undefined, "DELETE").catch(() => {});
}
// A converted stream that sends nothing while the film waits for it has stalled: playing, with
// nothing left to show, for mediaStallSeconds (paused or still-buffered time does not count). It is
// restarted where the film stands, the waiting banner showing the gap. Three stalls within two
// minutes are shown as a failure instead.
const mediaStallSeconds = 15, mediaStalls = new WeakMap();
function mediaStreamRead(reader, player, seconds = mediaStallSeconds) {
  return new Promise((resolve, reject) => {
    let idle = 0;
    const timer = setInterval(() => {
      if (player.paused || player.readyState >= 3 || ++idle < seconds) return;
      clearInterval(timer);
      const error = Error("Playback stalled."); error.name = "StreamStalled";
      reject(error);
    }, 1000);
    reader.read().then(value => { clearInterval(timer); resolve(value); }, error => { clearInterval(timer); reject(error); });
  });
}
function mediaStallRestart(player) {
  const now = Date.now(), recent = (mediaStalls.get(player) || []).filter(at => now - at < 120000);
  if (recent.length >= 3) return false;
  mediaStalls.set(player, [...recent, now]);
  // The old stream's slot is released (its DELETE answered) before the new stream is asked for.
  mediaChangeQuality({position: mediaFilmPosition(player)}, true).catch(error => mediaCodecShow(error.message));
  const status = $("media-stream-wait");
  status.textContent = say("Waiting for the server to start this video…", "En attente d’une place sur le serveur de lecture…");
  status.hidden = false;
  return true;
}
function mediaStreamError(player, stream, error) {
  if (stream.abort.signal.aborted || mediaStreams.get(player) !== stream) return;
  if (error?.name === "StreamStalled" && mediaStallRestart(player)) return;
  stream.abort.abort();
  $("media-stream-wait").hidden = true;
  api(stream.cancel, undefined, "DELETE").catch(() => {});
  // An original whose stream fails is retried converted at its own resolution; a conversion that
  // fails is shown.
  const lower = mediaQualityFallback(mediaPlaybackFacts.get(player.dataset.mediaId), mediaQuality, mediaSwitching);
  if (lower) { mediaChangeQuality({quality:lower}, true).catch(() => mediaCodecShow(error.message)); return; }
  $("media-codec-message").textContent = error.message || say("Compatible playback failed.", "La lecture compatible a échoué.");
  $("media-codec-error").hidden = false;
  mediaPlayerEnvironment();
}
function mediaWait(target, event, signal) {
  return new Promise((resolve, reject) => {
    const clean = () => {target.removeEventListener(event, done); target.removeEventListener("error", failed); signal.removeEventListener("abort", failed);};
    const done = () => {clean(); resolve();};
    const failed = () => {clean(); reject(signal.aborted ? new DOMException("Cancelled", "AbortError") : Error("Video stream failed."));};
    if (signal.aborted) {failed(); return;}
    target.addEventListener(event, done, {once: true}); target.addEventListener("error", failed, {once: true}); signal.addEventListener("abort", failed, {once: true});
  });
}
async function mediaAppendChunk(buffer, player, chunk, signal) {
  let lastRemovalAt = -1;
  for (;;) {
    signal.throwIfAborted();
    try {
      buffer.appendBuffer(chunk);
    } catch (error) {
      if (error.name !== "QuotaExceededError" || !buffer.buffered.length) throw error;
      // Memory limits are in bytes. A high-bitrate film can fill the buffer
      // well before the usual time-based cleanup. Retry these same bytes once there is room.
      const oldest = buffer.buffered.start(0);
      const end = buffer.buffered.end(buffer.buffered.length - 1);
      // Wait until eviction can reclaim a useful amount. Short buffers must
      // start reclaiming sooner, before the playhead runs out of video.
      const reclaimAt = Math.min(end, Math.max(oldest + Math.min(10, (end - oldest) / 2), lastRemovalAt + 1));
      while (player.currentTime < reclaimAt) await mediaWait(player, "timeupdate", signal);
      const cutoff = player.currentTime - Math.min(5, (player.currentTime - oldest) / 2);
      if (cutoff <= oldest || player.currentTime <= lastRemovalAt) throw error;
      lastRemovalAt = player.currentTime;
      buffer.remove(0, cutoff);
      await mediaWait(buffer, "updateend", signal);
      continue;
    }
    await mediaWait(buffer, "updateend", signal);
    return;
  }
}
// A copied picture starts at the keyframe before the asked position, so the stream can begin
// earlier than asked. Once the stream holds the asked position, the film time of stream time 0
// becomes that real start and the player moves on to the asked position, both at once; until
// then the asked position stands. (Seeking earlier is clamped: the stream's length is unknown.)
function mediaStreamBegins(player, stream, asked, begins) {
  if (!Number.isFinite(begins) || begins < 0 || Math.abs(begins - asked) < 0.001) return;
  stream.begins = {asked, begins};
  mediaStreamPlace(player, stream);
}
// Where the player reads from while a real start is pending: the asked position in the stream.
function mediaStreamTarget(player, stream) {
  return stream.begins ? Math.max(player.currentTime, stream.begins.asked - stream.begins.begins) : player.currentTime;
}
function mediaStreamPlace(player, stream) {
  const pending = stream.begins;
  if (!pending || mediaStreams.get(player) !== stream || player.readyState < 1) return;
  const skip = pending.asked - pending.begins, held = player.buffered;
  if (skip > 0.05 && !(held.length && held.end(held.length - 1) > skip)) return;
  stream.begins = null;
  player.dataset.streamOffset = String(pending.begins);
  if (skip > 0.05) player.currentTime = skip;
  mediaPositionCaptions();
}
function mediaStreamLoad(player, id, start) {
  const playbackId = mediaNewSourceToken(), client = media.playerClient || mediaClient();
  const base = `media/items/${encodeURIComponent(id)}/playback`;
  const query = new URLSearchParams({client_id:client, playback_id:playbackId, quality:mediaQuality, start, audio:mediaAudioChoice});
  const url = new URL(`api/${base}/stream?${query}`,location.href).href;
  const stream = {abort:new AbortController(), cancel:`${base}/${playbackId}?${new URLSearchParams({client_id:client})}`, objectURL:null};
  mediaStreams.set(player,stream);
  player.dataset.streamOffset=String(start); player.dataset.streamQuality=mediaQuality;
  const mime=mediaStreamType(mediaPlaybackFacts.get(id), mediaQuality);
  const Source = mediaStreamSource(mime);
  if (!Source) {
    player.src=url+"&wait=hold"; player.load(); return;
  }
  const managed = Source === globalThis.ManagedMediaSource;
  if (managed) {
    // WebKit exposes a local managed stream only when an AirPlay alternative is
    // supplied or remote playback is disabled on this element.
    stream.remotePlayback = player.disableRemotePlayback;
    player.disableRemotePlayback = true;
  }
  const source=new Source(), signal=stream.abort.signal;
  const opened=mediaWait(source,"sourceopen",signal);
  stream.objectURL=URL.createObjectURL(source); player.src=stream.objectURL; player.load();
  (async()=>{
    await opened;
    const buffer=source.addSourceBuffer(mime);
    let response;
    do {
      response = await fetch(url+"&wait=poll", {signal});
      if (response.status === 429) {
        const status = $("media-stream-wait");
        if (status.hidden && !signal.aborted) {
          status.textContent = say("Waiting for the server to start this video…", "En attente d’une place sur le serveur de lecture…");
          status.hidden = false;
        }
        await response.body?.cancel();
        await new Promise(resolve => setTimeout(resolve, 1000));
      }
    } while (response.status === 429 && !signal.aborted);
    if (signal.aborted) return;
    $("media-stream-wait").hidden = true;
    if(!response.ok){let detail;try{detail=(await response.json()).detail;}catch{}throw Error(detail||`Playback failed (${response.status}).`);}
    mediaStreamBegins(player, stream, Number(start), Number(response.headers.get("X-Stream-Start") ?? start));
    const reader=response.body.getReader();
    try {
      while(!signal.aborted){
        if (managed && source.streaming === false) await mediaWait(source, "startstreaming", signal);
        while (buffer.buffered.length && buffer.buffered.end(buffer.buffered.length - 1) - mediaStreamTarget(player, stream) > 25) {
          await mediaWait(player, "timeupdate", signal);
        }
        if (buffer.buffered.length && buffer.buffered.start(0) < player.currentTime - 15) {
          buffer.remove(0, player.currentTime - 8);
          await mediaWait(buffer, "updateend", signal);
        }
        const {done,value}=await mediaStreamRead(reader, player);if(done)break;
        await mediaAppendChunk(buffer, player, value, signal);
        mediaStreamPlace(player, stream);
        mediaPlayerEnvironment();
      }
      if(!signal.aborted&&source.readyState==="open")source.endOfStream();
    } finally {await reader.cancel().catch(()=>{});}
  })().catch(error=>mediaStreamError(player,stream,error));
}
async function mediaChangeQuality(values={}, recovering=false) {
  if(mediaSwitching)throw Error(say("Playback is changing. Please wait.","Le lecteur change de source. Patientez."));
  const player=mediaPlayer(), id=player.dataset.mediaId, facts=mediaPlaybackFacts.get(id);
  const quality=values.quality ?? mediaQuality;
  if(!id || media.preview || !(quality==="original"?(facts?.qualities||["original"]).includes(quality):mediaQualityConverted(facts,quality)))throw Error(say("Quality unavailable.","Qualité indisponible."));
  if(values.audio!==undefined && !facts.audio.some(track=>track.id===values.audio))throw Error("Audio track unavailable.");
  const resume = recovering ? player.dataset.playRequested === "true" : !player.paused;
  const rate=player.playbackRate, source=player.dataset.sourceToken;
  const start=Math.max(0, Math.min((facts?.duration || mediaFilmDuration(player))-0.1,values.position ?? mediaFilmPosition(player)));
  mediaSwitching=true;
  try {
    await mediaStreamStop(player);
    if(player.dataset.sourceToken!==source)return;
    player.pause(); player.removeAttribute("src");player.load();
    mediaQuality=quality; if(values.audio!==undefined)mediaAudioChoice=values.audio;
    player.dataset.sourceToken=mediaNewSourceToken(); media.trackResult=null;
    $("media-codec-error").hidden=true;
    player.onloadedmetadata=()=>{if(quality==="original")player.currentTime=start;};
    if(quality==="original"){delete player.dataset.streamOffset;delete player.dataset.streamQuality;player.src=mediaURL(id);player.load();}
    else mediaStreamLoad(player,id,start);
    mediaPositionCaptions();
    player.defaultPlaybackRate=rate;player.playbackRate=rate;
  } finally {mediaSwitching=false;}
  // The replacement can itself fail (e.g. copied HEVC). Let its error advance
  // to H.264 even while the promise returned by play() is pending.
  if(resume)await mediaTryPlay(player);
  mediaPlayerEnvironment();
}
async function mediaSeek(position) {
  const player=mediaPlayer();
  if(!player.dataset.streamOffset){player.currentTime=Math.max(0,Math.min(mediaFilmDuration(player),position));return;}
  const local=position-Number(player.dataset.streamOffset);
  for(let i=0;i<player.buffered.length;i++)if(local>=player.buffered.start(i)&&local<=player.buffered.end(i)){player.currentTime=local;return;}
  await mediaChangeQuality({position});
}
