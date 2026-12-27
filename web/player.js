/* Plays what the server says: whole songs through Apple's MusicKit, or previews without a key. */
import { say } from '/web/common.js';

// Apple plays one song at a time, so songs cannot overlap. Instead the next one is loaded beforehand,
// the old one fades out and the new one fades in at once. Seconds, CUT is what is left of a song then.
const FADE = 1.2, END_FADE = 6, FADE_IN = 2, CUT = 0.7;
const sleep = s => new Promise(r => setTimeout(r, s * 1000));
/* MusicKit now and then never answers. Waiting for ever would block everything the server says later. */
const PATIENCE = 12;
const within = (job, s = PATIENCE) => Promise.race([job, sleep(s).then(() => { throw Object.assign(new Error(say('Apple Music does not answer')), { hung: true }); })]);

function loadMusicKit() {
  return new Promise((done, failed) => {
    if (window.MusicKit) return done();
    document.addEventListener('musickitloaded', () => done(), { once: true });
    const script = document.createElement('script');
    script.src = 'https://js-cdn.music.apple.com/musickit/v3/musickit.js';
    script.onerror = () => failed(new Error(say('Apple’s MusicKit does not load, is there an internet connection?')));
    document.head.append(script);
  });
}

class Preview {
  audio = new Audio();
  constructor(ended) { this.audio.onended = ended; }
  async play(song, at) {
    if (!song.preview) throw new Error(say('there is no preview'));
    this.audio.src = song.preview;
    this.audio.currentTime = at;
    await this.audio.play();
  }
  pause() { this.audio.pause(); }
  resume() { return this.audio.play(); }
  stop() { this.audio.pause(); }
  set volume(v) { this.audio.volume = v; }
  get playing() { return !this.audio.paused; }
  get position() { return this.audio.currentTime || 0; }
  get duration() { return this.audio.duration || 0; }
}

class Apple {
  constructor(music, ended) {
    this.music = music;
    music.autoplayEnabled = false;
    music.addEventListener('playbackStateDidChange', e => {
      if (e.state === MusicKit.PlaybackStates.completed) ended();
    });
    // The old song ended before the server said what comes next, so MusicKit went on to the prepared one.
    music.addEventListener('nowPlayingItemDidChange', ({ item }) => {
      if (this.busy || !this.ready || !item || item === this.item) return;
      this.item = item;
      this.ahead = true;
      ended();
    });
  }
  /* Loads the song that will probably come next. */
  async prepare(song) {
    if (this.ready === song.uri || this.busy) return;
    this.ready = null;
    await this.music.playNext({ song: song.uri.replace('apple:', '') }, true); // true: instead of one prepared before
    this.ready = song.uri;
  }
  async play(song, at) {
    const ready = this.ready === song.uri && at <= 1, ahead = this.ahead;
    this.busy = true;
    this.ready = null;
    this.ahead = false;
    try {
      if (!ready || !await this.advance(ahead)) await this.load(song, at);
      this.item = this.music.nowPlayingItem;
    } finally { this.busy = false; }
  }
  /* On to the prepared song. False if that fails, then it is loaded as usual. */
  async advance(ahead) {
    try {
      if (!ahead) await within(this.music.skipToNextItem(), 4);
      if (!this.music.isPlaying) await within(this.music.play(), 4);
      return this.music.isPlaying && this.music.nowPlayingItem !== (ahead ? null : this.item);
    } catch { return false; }
  }
  async load(song, at) {
    await within(this.music.stop(), 3).catch(() => {});
    // Apple's servers now and then fail for a moment, that is no reason to skip a song.
    for (const pause of [0.4, 1, 2, null]) {
      try {
        await this.music.setQueue({ song: song.uri.replace('apple:', '') });
        break;
      } catch (e) {
        if (pause === null) throw e;
        await sleep(pause);
      }
    }
    await this.music.play();
    if (at > 1) await this.music.seekToTime(at);
  }
  pause() { return this.music.pause(); }
  resume() { return this.music.play(); }
  stop() { return this.music.stop(); }
  set volume(v) { this.music.volume = v; }
  get playing() { return this.music.isPlaying; }
  get position() { return this.music.currentPlaybackTime || 0; }
  get duration() { return this.music.currentPlaybackDuration || 0; }
  async save(name, ids) {
    await this.music.api.music('/v1/me/library/playlists', {}, { fetchOptions: { method: 'POST', body: JSON.stringify({
      attributes: { name, description: say('Played by AI Party Player') },
      relationships: { tracks: { data: ids.map(id => ({ id, type: 'songs' })) } },
    }) } });
  }
}

/* Loads everything beforehand, so that start() can open Apple's sign-in right in the click. */
export async function prepare({ token, storefront }) {
  if (!token) return null;
  await loadMusicKit();
  await MusicKit.configure({ developerToken: token, storefrontId: storefront, app: { name: 'AI Party Player', build: '1.0' } });
  return MusicKit.getInstance();
}

export async function start(music, onStatus) {
  let serial = 0, volume = 0.8, level = 1, socket, loading = false, wanted = false, finished = 0, jobs = Promise.resolve();
  const send = msg => socket?.readyState === 1 && socket.send(JSON.stringify({ serial, ...msg }));
  const ended = () => { if (!loading && finished !== serial) { finished = serial; send({ type: 'ended' }); } };
  if (music) {
    await music.authorize();
    if (!music.isAuthorized) throw new Error(say('You have to sign in to Apple Music'));
  }
  const out = music ? new Apple(music, ended) : new Preview(ended);
  const setLevel = v => { level = v; out.volume = volume * v; };
  const fade = async () => { for (let i = 9; i >= 0 && out.playing; i--) { setLevel(level * i / (i + 1)); await sleep(FADE / 10); } };

  let rising = 0;
  const rise = () => { // in the background, meanwhile the server may say something
    clearInterval(rising);
    let step = 0;
    rising = setInterval(() => { setLevel(Math.min(++step / 10, 1)); if (step >= 10) clearInterval(rising); }, FADE_IN * 100);
  };

  async function handle(msg) {
    if (msg.cmd === 'prepare') return void await within(out.prepare?.(msg.song)).catch(() => {});
    if (msg.cmd === 'volume') { volume = msg.volume / 100; setLevel(level); }
    if (msg.cmd === 'play') {
      if (msg.serial < newest) return; // skipped again meanwhile
      loading = true;
      clearInterval(rising);
      // The host went on early: the old song keeps playing until the new one is loaded.
      if (out.playing && msg.at <= 1) await within(out.prepare?.(msg.song), 4).catch(() => {});
      if (msg.serial < newest) { loading = false; return; }
      if (out.playing && out.duration - out.position > 1) await fade();
      serial = msg.serial; volume = msg.volume / 100; wanted = true;
      try {
        setLevel(0);
        await within(out.play(msg.song, msg.at), PATIENCE + 8);
        rise();
        onStatus('');
      } catch (e) {
        // After a hang the server notices the silence itself, the song is not to blame.
        if (e?.hung) onStatus(say('Apple Music does not answer, trying again. If that does not help, reload this page.'));
        else send({ type: 'failed', error: e?.message || String(e) });
      }
      loading = false;
    }
    if (msg.cmd === 'pause') { wanted = false; await within(out.pause(), 3); }
    if (msg.cmd === 'resume') { wanted = true; await within(out.resume()); }
    if (msg.cmd === 'stop') { wanted = false; await within(out.stop(), 3); }
    if (msg.cmd === 'save') {
      try { await out.save(msg.name, msg.ids); send({ type: 'saved' }); } catch (e) { send({ type: 'saved', error: e?.message || String(e) }); }
    }
    if (msg.cmd === 'replaced') { wanted = false; await out.stop(); closed = true; onStatus(say('The music now plays in another window'), true); }
    report();
  }
  const report = () => { if (!loading && serial) send({ type: 'state', playing: out.playing, position: out.position, duration: out.duration }); };

  let newest = 0, closed = false;
  const connect = () => {
    socket = new WebSocket(`ws://${location.host}/api/host/player/ws`);
    socket.onmessage = e => {
      const msg = JSON.parse(e.data);
      if (msg.cmd === 'play') newest = msg.serial;
      jobs = jobs.then(() => handle(msg)).catch(err => onStatus(err?.message || String(err)));
    };
    socket.onclose = () => { if (!closed) { onStatus(say('Lost the connection to the app, trying again')); setTimeout(connect, 2000); } };
    socket.onopen = () => { newest = 0; onStatus(''); };
  };
  connect();
  setInterval(() => {
    if (!loading && wanted && out.playing && out.duration) {
      const left = out.duration - out.position;
      if (left < END_FADE) {
        clearInterval(rising);
        setLevel(Math.max((left - CUT) / (END_FADE - CUT), 0));
      }
      if (left < CUT) ended();
    }
  }, 200);
  setInterval(report, 1000);
}
