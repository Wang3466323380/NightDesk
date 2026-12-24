// Built-in Web Audio API Lo-Fi Synth + Ambient Sound Mixer + Local Mute vs Room Control
// Zero external dependencies for Lo-Fi channels; opt-in safe HTTPS remote audio with automatic fallback.

class CyberAudioEngine {
  constructor() {
    this.ctx = null;
    this.unlocked = false;
    this.localMuted = true; // Starts muted until user taps local play/unmute
    this.allowRemoteAudio = false;
    this.masterGain = null;
    this.musicGain = null;
    this.musicVolume = 0.55;
    this.schedulerTimer = null;
    this.stepIndex = 0;
    this.clockOffsetSec = 0; // localSec - serverSec
    this.bestRttMs = Infinity;
    this.onRemoteError = null;

    this.ambientNodes = {};
    this.ambientVolumes = { rain: 0, fire: 0, wave: 0 };

    this.musicState = {
      mode: "synth",
      track_id: "midnight_rhodes",
      audio_url: "",
      is_playing: true,
      started_at: Date.now() / 1000,
      paused_offset: 0,
    };

    this.htmlAudio = new Audio();
    this.htmlAudio.crossOrigin = "anonymous";
    this.htmlAudio.loop = true;
    this.htmlAudio.volume = this.musicVolume;
    this.htmlAudio.onerror = () => {
      if (this.musicState.mode === "url" && this.allowRemoteAudio && !this.localMuted) {
        this.htmlAudio.pause();
        this._startSynth();
        if (this.onRemoteError) this.onRemoteError("外部音频加载失败，已自动切回内置 Lo-Fi 频道");
      }
    };

    this.tracks = {
      midnight_rhodes: {
        bpm: 74,
        wave: "triangle",
        cutoff: 1100,
        chords: [
          [53, 57, 60, 64, 67],
          [52, 55, 59, 62, 67],
          [50, 53, 57, 60, 64],
          [48, 52, 55, 59, 62],
        ],
        melody: [72, null, 74, 76, null, 72, 69, null, 71, null, 67, null, 69, 67, 64, null],
      },
      rainy_jazz: {
        bpm: 68,
        wave: "sine",
        cutoff: 950,
        chords: [
          [50, 53, 57, 60, 64],
          [43, 53, 57, 59, 64],
          [48, 52, 55, 59, 62],
          [45, 52, 55, 57, 60],
        ],
        melody: [69, null, 72, null, 71, 67, null, 64, 67, null, 69, 72, null, 71, null, null],
      },
      starlight_piano: {
        bpm: 64,
        wave: "sine",
        cutoff: 1500,
        chords: [
          [57, 60, 64, 67],
          [53, 57, 60, 64],
          [48, 52, 55, 60],
          [55, 59, 62, 67],
        ],
        melody: [76, null, 79, null, 81, null, 79, 76, 72, null, 74, null, 76, null, null, null],
      },
      cyber_chill: {
        bpm: 80,
        wave: "sawtooth",
        cutoff: 720,
        chords: [
          [45, 52, 55, 59, 64],
          [41, 48, 52, 55, 60],
          [48, 55, 59, 62, 64],
          [43, 50, 54, 57, 62],
        ],
        melody: [64, 67, null, 71, 72, null, 71, 67, 64, null, 62, 64, null, 67, null, null],
      },
    };
  }

  midiToFreq(midi) {
    return 440 * Math.pow(2, (midi - 69) / 12);
  }

  updateClockSync(serverTimeSec, rttMs = 0) {
    if (!serverTimeSec) return;
    const estLocalAtServer = Date.now() / 1000 - rttMs / 2000;
    const sample = estLocalAtServer - serverTimeSec;
    if (rttMs <= this.bestRttMs + 80 || this.bestRttMs === Infinity) {
      this.bestRttMs = Math.min(this.bestRttMs, rttMs || 60);
      this.clockOffsetSec = this.clockOffsetSec === 0 ? sample : this.clockOffsetSec * 0.7 + sample * 0.3;
    }
  }

  serverNowSec() {
    return Date.now() / 1000 - this.clockOffsetSec;
  }

  _ensureContext() {
    if (!this.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      this.ctx = new AC();
      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = 0.85;
      this.masterGain.connect(this.ctx.destination);

      this.musicGain = this.ctx.createGain();
      this.musicGain.gain.value = this.musicVolume;
      this.musicGain.connect(this.masterGain);

      this._initAmbientChannels();
    }
    if (this.ctx.state === "suspended") {
      this.ctx.resume();
    }
    this.unlocked = true;
  }

  toggleLocalMute() {
    this._ensureContext();
    this.localMuted = !this.localMuted;
    this.applyMusicState();
    return !this.localMuted;
  }

  setLocalMuted(muted) {
    if (!muted) this._ensureContext();
    this.localMuted = Boolean(muted);
    if (this.unlocked) this.applyMusicState();
  }

  setAllowRemoteAudio(allow) {
    this.allowRemoteAudio = Boolean(allow);
    if (this.unlocked) this.applyMusicState();
  }

  setMusicVolume(v) {
    this.musicVolume = Math.max(0, Math.min(1, Number(v)));
    this.htmlAudio.volume = this.musicVolume;
    if (this.musicGain && this.ctx) {
      this.musicGain.gain.setTargetAtTime(this.musicVolume, this.ctx.currentTime, 0.05);
    }
  }

  syncState(music, serverTime) {
    if (serverTime) this.updateClockSync(serverTime, 60);
    this.musicState = { ...music };
    if (this.unlocked) {
      this.applyMusicState();
    }
  }

  applyMusicState() {
    if (!this.unlocked) return;
    this._stopSynth();

    if (this.localMuted || !this.musicState.is_playing) {
      this.htmlAudio.pause();
      return;
    }

    if (this.musicState.mode === "url" && this.musicState.audio_url && this.allowRemoteAudio) {
      const srcChanged = this.htmlAudio.src !== this.musicState.audio_url;
      if (srcChanged) {
        this.htmlAudio.src = this.musicState.audio_url;
      }
      const elapsed = Math.max(0, this.serverNowSec() - (this.musicState.started_at || 0));
      const trySeekAndPlay = () => {
        if (this.htmlAudio.duration && isFinite(this.htmlAudio.duration) && this.htmlAudio.duration > 5) {
          const target = elapsed % this.htmlAudio.duration;
          if (Math.abs(this.htmlAudio.currentTime - target) > 3.0) {
            try { this.htmlAudio.currentTime = target; } catch (_) {}
          }
        }
        this.htmlAudio.play().catch(() => {});
      };
      if (srcChanged) this.htmlAudio.onloadedmetadata = trySeekAndPlay;
      trySeekAndPlay();
    } else {
      this.htmlAudio.pause();
      this._startSynth();
    }
  }

  _startSynth() {
    const track = this.tracks[this.musicState.track_id] || this.tracks.midnight_rhodes;
    const stepMs = (60 / track.bpm / 2) * 1000;
    const elapsed = Math.max(0, this.serverNowSec() - (this.musicState.started_at || 0));
    this.stepIndex = Math.floor((elapsed * 1000) / stepMs) % 32;

    const tick = () => {
      if (!this.ctx || this.localMuted || !this.musicState.is_playing) return;
      const now = this.ctx.currentTime + 0.03;
      const chordIdx = Math.floor(this.stepIndex / 8) % track.chords.length;
      const posInBar = this.stepIndex % 8;

      if (posInBar === 0) {
        this._playChord(track.chords[chordIdx], now, (stepMs * 7.6) / 1000, track.wave, track.cutoff);
      }
      if (posInBar === 0 || posInBar === 5) this._playSoftKick(now);
      if (posInBar === 4) this._playSoftSnare(now);
      const note = track.melody[this.stepIndex % track.melody.length];
      if (note && (this.stepIndex % 2 === 0 || Math.random() > 0.35)) {
        this._playNote(note, now, (stepMs * 1.9) / 1000, 0.085);
      }
      this.stepIndex = (this.stepIndex + 1) % 32;
    };

    tick();
    this.schedulerTimer = setInterval(tick, stepMs);
  }

  _stopSynth() {
    if (this.schedulerTimer) {
      clearInterval(this.schedulerTimer);
      this.schedulerTimer = null;
    }
  }

  _playChord(notes, time, duration, wave, cutoff) {
    const filter = this.ctx.createBiquadFilter();
    filter.type = "lowpass";
    filter.frequency.setValueAtTime(cutoff, time);
    filter.frequency.exponentialRampToValueAtTime(Math.max(350, cutoff * 0.45), time + duration);

    const chordGain = this.ctx.createGain();
    chordGain.gain.setValueAtTime(0.0001, time);
    chordGain.gain.linearRampToValueAtTime(0.14 / Math.sqrt(notes.length), time + 0.08);
    chordGain.gain.exponentialRampToValueAtTime(0.0008, time + duration);

    filter.connect(chordGain);
    chordGain.connect(this.musicGain);

    notes.forEach((midi, idx) => {
      const osc = this.ctx.createOscillator();
      osc.type = wave;
      osc.frequency.setValueAtTime(this.midiToFreq(midi), time);
      osc.detune.setValueAtTime(idx % 2 === 0 ? -4 : 4, time);
      osc.connect(filter);
      osc.start(time + idx * 0.018);
      osc.stop(time + duration + 0.08);
    });
  }

  _playNote(midi, time, duration, vol) {
    const osc = this.ctx.createOscillator();
    const g = this.ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(this.midiToFreq(midi), time);
    g.gain.setValueAtTime(0.0001, time);
    g.gain.linearRampToValueAtTime(vol, time + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0008, time + duration);
    osc.connect(g);
    g.connect(this.musicGain);
    osc.start(time);
    osc.stop(time + duration + 0.05);
  }

  _playSoftKick(time) {
    const osc = this.ctx.createOscillator();
    const g = this.ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(110, time);
    osc.frequency.exponentialRampToValueAtTime(42, time + 0.14);
    g.gain.setValueAtTime(0.13, time);
    g.gain.exponentialRampToValueAtTime(0.001, time + 0.18);
    osc.connect(g);
    g.connect(this.musicGain);
    osc.start(time);
    osc.stop(time + 0.2);
  }

  _playSoftSnare(time) {
    const bufferSize = this.ctx.sampleRate * 0.08;
    const buffer = this.ctx.createBuffer(1, bufferSize, this.ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < bufferSize; i++) data[i] = Math.random() * 2 - 1;
    const src = this.ctx.createBufferSource();
    src.buffer = buffer;

    const filter = this.ctx.createBiquadFilter();
    filter.type = "bandpass";
    filter.frequency.value = 1400;

    const g = this.ctx.createGain();
    g.gain.setValueAtTime(0.045, time);
    g.gain.exponentialRampToValueAtTime(0.001, time + 0.08);

    src.connect(filter);
    filter.connect(g);
    g.connect(this.musicGain);
    src.start(time);
  }

  _createPinkNoiseBuffer(seconds = 4) {
    const length = this.ctx.sampleRate * seconds;
    const buffer = this.ctx.createBuffer(1, length, this.ctx.sampleRate);
    const out = buffer.getChannelData(0);
    let b0 = 0, b1 = 0, b2 = 0, b3 = 0, b4 = 0, b5 = 0, b6 = 0;
    for (let i = 0; i < length; i++) {
      const white = Math.random() * 2 - 1;
      b0 = 0.99886 * b0 + white * 0.0555179;
      b1 = 0.99332 * b1 + white * 0.0750759;
      b2 = 0.96900 * b2 + white * 0.1538520;
      b3 = 0.86650 * b3 + white * 0.3104856;
      b4 = 0.55000 * b4 + white * 0.5329522;
      b5 = -0.7616 * b5 - white * 0.0168980;
      out[i] = (b0 + b1 + b2 + b3 + b4 + b5 + b6 + white * 0.5362) * 0.05;
      b6 = white * 0.115926;
    }
    return buffer;
  }

  _initAmbientChannels() {
    const buf = this._createPinkNoiseBuffer(4);
    const configs = {
      rain: { type: "bandpass", freq: 1150, q: 0.65, scale: 0.65 },
      fire: { type: "lowpass", freq: 380, q: 1.2, scale: 0.9 },
      wave: { type: "lowpass", freq: 620, q: 0.5, scale: 0.55 },
    };
    Object.entries(configs).forEach(([key, cfg]) => {
      const src = this.ctx.createBufferSource();
      src.buffer = buf;
      src.loop = true;

      const filter = this.ctx.createBiquadFilter();
      filter.type = cfg.type;
      filter.frequency.value = cfg.freq;
      filter.Q.value = cfg.q;

      const gain = this.ctx.createGain();
      gain.gain.value = (this.ambientVolumes[key] || 0) * cfg.scale;

      src.connect(filter);
      filter.connect(gain);
      gain.connect(this.masterGain);
      src.start();
      this.ambientNodes[key] = { gain, scale: cfg.scale };
    });
  }

  setAmbient(key, value) {
    const v = Math.max(0, Math.min(1, Number(value)));
    this.ambientVolumes[key] = v;
    if (!this.unlocked && v > 0) this._ensureContext();
    const node = this.ambientNodes[key];
    if (node && this.ctx) {
      node.gain.gain.setTargetAtTime(v * node.scale, this.ctx.currentTime, 0.08);
    }
  }

  playChime() {
    if (!this.unlocked || !this.ctx || this.localMuted) return;
    const now = this.ctx.currentTime;
    [72, 76, 79, 84].forEach((m, i) => this._playNote(m, now + i * 0.12, 0.65, 0.14));
  }
}

window.cyberAudio = new CyberAudioEngine();
