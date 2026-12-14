"""The player places a stream that begins before the asked position (#45, media_stream.js)."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "src/torrentlinker/web/static/media_stream.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is needed")


def test_a_stream_that_begins_at_a_keyframe_plays_from_the_asked_position():
    program = r"""
    const assert = require("node:assert/strict");
    globalThis.localStorage = {getItem: () => null, setItem: () => {}};
    let placed = 0;
    globalThis.mediaPositionCaptions = () => { placed += 1; };
    require("vm").runInThisContext(require("fs").readFileSync(process.argv[1], "utf8"));
    let held = 0;  // seconds of the stream buffered
    const buffered = () => ({length: held ? 1 : 0, start: () => 0, end: () => held});
    const player = {readyState: 0, currentTime: 0, dataset: {streamOffset: "12.5"}};
    Object.defineProperty(player, "buffered", {get: buffered});
    const stream = {};
    mediaStreams.set(player, stream);

    mediaStreamBegins(player, stream, 12.5, 9.76);
    // Until the stream holds the asked position, the asked position stands (and is what is saved)
    // and the stream is read ahead from that position, not from its first second.
    assert.equal(mediaFilmPosition(player), 12.5);
    player.readyState = 1; held = 2;
    mediaStreamPlace(player, stream);
    assert.equal(player.dataset.streamOffset, "12.5");
    assert.equal(player.currentTime, 0);
    assert.ok(Math.abs(mediaStreamTarget(player, stream) - 2.74) < 1e-9);
    held = 3;
    mediaStreamPlace(player, stream);
    assert.equal(player.dataset.streamOffset, "9.76");
    assert.ok(Math.abs(player.currentTime - 2.74) < 1e-9);
    assert.ok(Math.abs(mediaFilmPosition(player) - 12.5) < 1e-9);
    assert.equal(placed, 1);  // subtitles follow the real start
    mediaStreamPlace(player, stream);  // applied once
    assert.equal(placed, 1);

    // A stream that begins where asked changes nothing.
    const exact = {readyState: 1, currentTime: 0, buffered: {length: 0},
      dataset: {streamOffset: "40"}};
    const same = {};
    mediaStreams.set(exact, same);
    mediaStreamBegins(exact, same, 40, 40);
    assert.equal(same.begins, undefined);
    assert.equal(exact.dataset.streamOffset, "40");

    // A stream replaced before it holds the asked position leaves the new one alone.
    const replaced = {readyState: 1, currentTime: 0, dataset: {streamOffset: "30"}};
    Object.defineProperty(replaced, "buffered", {get: buffered});
    const old = {};
    mediaStreams.set(replaced, old);
    held = 0;
    mediaStreamBegins(replaced, old, 30, 25);
    mediaStreams.set(replaced, {});
    held = 10;
    mediaStreamPlace(replaced, old);
    assert.equal(replaced.dataset.streamOffset, "30");
    assert.equal(replaced.currentTime, 0);
    process.stdout.write("passed");
    """
    result = subprocess.run(
        ["node", "-e", program, str(SCRIPT)], capture_output=True, text=True, timeout=10
    )
    assert result.stdout == "passed", result.stderr


def node(program: str) -> None:
    result = subprocess.run(
        ["node", "-e", program, str(SCRIPT)], capture_output=True, text=True, timeout=20
    )
    assert result.stdout == "passed", result.stderr


def test_a_stream_is_stalled_only_after_seconds_of_starving_playback():
    node(r"""
    const assert = require("node:assert/strict");
    globalThis.localStorage = {getItem: () => null, setItem: () => {}};
    require("vm").runInThisContext(require("fs").readFileSync(process.argv[1], "utf8"));
    const never = {read: () => new Promise(() => {})};
    (async () => {
      // Starving playback: stalled after the given seconds.
      const starving = {paused: false, readyState: 2};
      const began = Date.now();
      await assert.rejects(mediaStreamRead(never, starving, 2), {name: "StreamStalled"});
      assert.ok(Date.now() - began >= 1900);
      // Paused, or playing from what is still buffered: never stalled; data arriving resolves.
      for (const player of [{paused: true, readyState: 2}, {paused: false, readyState: 4}]) {
        let deliver;
        const late = {read: () => new Promise(resolve => { deliver = resolve; })};
        const pending = mediaStreamRead(late, player, 1);
        await new Promise(resolve => setTimeout(resolve, 2500));
        deliver({done: false, value: new Uint8Array([1])});
        assert.deepEqual((await pending).value, new Uint8Array([1]));
      }
      process.stdout.write("passed");
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """)


def test_a_stalled_stream_restarts_where_the_film_stands_after_its_slot_is_released():
    node(r"""
    const assert = require("node:assert/strict");
    globalThis.localStorage = {getItem: () => null, setItem: () => {}};
    const elements = {};
    globalThis.$ = id => (elements[id] ||= {hidden: true, textContent: ""});
    globalThis.say = en => en;
    const order = [];
    let released;
    globalThis.api = (path, body, method) => {
      order.push(`${method} ${path}`);
      return new Promise(resolve => { released = resolve; });
    };
    globalThis.media = {preview: null};
    globalThis.mediaNewSourceToken = () => "token";
    globalThis.mediaPositionCaptions = () => {};
    globalThis.mediaPlayerEnvironment = () => {};
    globalThis.mediaTryPlay = async () => {};
    globalThis.mediaCodecShow = message => order.push(`error ${message}`);
    require("vm").runInThisContext(require("fs").readFileSync(process.argv[1], "utf8"));
    globalThis.mediaStreamLoad = (player, id, start) => order.push(`load ${id} ${start}`);
    const player = {
      currentTime: 5, paused: false, playbackRate: 1, defaultPlaybackRate: 1,
      dataset: {mediaId: "film", streamOffset: "9.76", playRequested: "true", sourceToken: "a"},
      pause() {}, load() {}, removeAttribute() {},
    };
    globalThis.mediaPlayer = () => player;
    mediaPlaybackFacts.set("film", {sound: true, duration: 70, audio: [{id: 0}]});
    mediaQuality = "sound";
    const stream = {abort: new AbortController(), cancel: "old-stream"};
    mediaStreams.set(player, stream);
    const stalled = Error("Playback stalled."); stalled.name = "StreamStalled";
    (async () => {
      mediaStreamError(player, stream, stalled);
      await new Promise(resolve => setTimeout(resolve, 10));
      // The old stream is cancelled and the gap shown; nothing new is asked for yet.
      assert.deepEqual(order, ["DELETE old-stream"]);
      assert.ok(stream.abort.signal.aborted);
      assert.equal(elements["media-stream-wait"].hidden, false);
      released({ok: true});
      await new Promise(resolve => setTimeout(resolve, 10));
      assert.deepEqual(order, ["DELETE old-stream", "load film 14.76"]);
      // A fourth stall within two minutes is shown as a failure, not restarted again.
      for (let i = 0; i < 2; i += 1) {
        const again = {abort: new AbortController(), cancel: `stream-${i}`};
        mediaStreams.set(player, again);
        mediaStreamError(player, again, stalled);
        await new Promise(resolve => setTimeout(resolve, 10));
        released({ok: true});
        await new Promise(resolve => setTimeout(resolve, 10));
      }
      const last = {abort: new AbortController(), cancel: "stream-last"};
      mediaStreams.set(player, last);
      order.length = 0;
      mediaStreamError(player, last, stalled);
      assert.ok(!order.some(step => step.startsWith("load")));
      assert.equal(elements["media-codec-error"].hidden, false);
      process.stdout.write("passed");
    })().catch(error => { console.error(error); process.exitCode = 1; });
    """)
