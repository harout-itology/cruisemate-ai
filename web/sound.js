"use strict";

/* ==========================================================================
   SOUND EFFECTS
   Off on every visit until the visitor turns them on. Nothing plays, and no audio
   is set up, before that click. Every sound is made with Web Audio, so there are
   no sound files to download.
   ========================================================================== */
function makeSound() {
  let on = false;

  const VOLUME = 1;
  let ctx, master, noise, suspendTimer, pings;
  const lastPlayed = {};

  function setUp() {
    ctx = new AudioContext();
    master = new GainNode(ctx, { gain: 0 });
    master.connect(ctx.destination);

    noise = ctx.createBuffer(1, ctx.sampleRate * 4, ctx.sampleRate);
    const samples = noise.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = Math.random() * 2 - 1;

    // The sea in the porthole: soft noise that swells in time with the front wave (4.5s).
    const water = new AudioBufferSourceNode(ctx, { buffer: noise, loop: true });
    const soften = new BiquadFilterNode(ctx, { type: "lowpass", frequency: 480 });
    const swell = new GainNode(ctx, { gain: 0.6 });
    const tide = new OscillatorNode(ctx, { frequency: 1 / 4.5 });
    const tideDepth = new GainNode(ctx, { gain: 0.4 });
    const sea = new GainNode(ctx, { gain: 0.05 });
    tide.connect(tideDepth).connect(swell.gain);
    water.connect(soften).connect(swell).connect(sea).connect(master);
    water.start();
    tide.start();
  }

  function envelope(start, attack, length, gain) {
    const node = new GainNode(ctx, { gain: 0 });
    node.gain.setValueAtTime(0, start);
    node.gain.linearRampToValueAtTime(gain, start + attack);
    node.gain.exponentialRampToValueAtTime(0.0001, start + length);
    node.connect(master);
    return node;
  }
  /** A note, sliding to `to` if given. Times are in seconds. */
  function tone(freq, { to = freq, at = 0, length = 0.2, gain = 0.15, type = "sine", attack = 0.008 } = {}) {
    const start = ctx.currentTime + at;
    const osc = new OscillatorNode(ctx, { type, frequency: freq });
    osc.frequency.setValueAtTime(freq, start);
    osc.frequency.exponentialRampToValueAtTime(to, start + length);
    osc.connect(envelope(start, attack, length, gain));
    osc.start(start);
    osc.stop(start + length);
  }
  /** A breath of air, for things that move. */
  function swish(from, to, { at = 0, length = 0.35, gain = 0.12 } = {}) {
    const start = ctx.currentTime + at;
    const air = new AudioBufferSourceNode(ctx, { buffer: noise });
    const band = new BiquadFilterNode(ctx, { type: "bandpass", Q: 1.2, frequency: from });
    band.frequency.setValueAtTime(from, start);
    band.frequency.exponentialRampToValueAtTime(to, start + length);
    air.connect(band).connect(envelope(start, length * 0.4, length, gain));
    air.start(start, Math.random() * 3);
    air.stop(start + length);
  }

  const EFFECTS = {
    on()     { tone(523, { length: 0.25 }); tone(784, { at: 0.1, length: 0.35 }); },
    type()   { tone(1500 + Math.random() * 350, { to: 900, length: 0.035, gain: 0.05, type: "triangle", attack: 0.002 }); },
    hover()  { tone(620, { to: 760, length: 0.07, gain: 0.05 }); },
    tap()    { tone(520, { to: 340, length: 0.08, gain: 0.12, type: "triangle", attack: 0.002 }); },
    bubble() { tone(380, { to: 820, at: 0.1, length: 0.1, gain: 0.08 }); },
    send()   { swish(500, 3200, { length: 0.4, gain: 0.2 }); tone(440, { to: 880, length: 0.2, gain: 0.07 }); },
    stop()   { tone(420, { to: 210, length: 0.18, gain: 0.14, type: "triangle" }); },
    nudge()  { tone(230, { to: 190, length: 0.1, gain: 0.16, type: "triangle" }); tone(200, { to: 160, at: 0.14, length: 0.14, gain: 0.16, type: "triangle" }); },
    light()  { tone(523, { gain: 0.1 }); tone(1046, { at: 0.08, length: 0.35, gain: 0.08 }); },
    dark()   { tone(523, { gain: 0.1 }); tone(330, { at: 0.08, length: 0.4, gain: 0.1 }); },
    ping()   { tone(990, { length: 0.6, gain: 0.05 }); tone(990, { at: 0.22, length: 0.5, gain: 0.02 }); },
    horn()   { for (const freq of [116, 146, 233]) tone(freq, { length: 2, gain: 0.04, type: "triangle", attack: 0.25 }); },

    // Emma's poses. The names match data-emma in styles.css.
    ready()     { swish(700, 1500, { length: 0.3, gain: 0.07 }); },
    searching() { swish(1100, 500, { length: 0.45 }); tone(300, { to: 260, at: 0.38, length: 0.07, gain: 0.08, type: "triangle" }); },
    talking()   { swish(600, 1300); tone(659, { length: 0.22, gain: 0.08 }); tone(880, { at: 0.09, length: 0.35, gain: 0.08 }); },
    delight()   {
      [784, 988, 1175].forEach((freq, i) => tone(freq, { at: i * 0.07, length: 0.3, gain: 0.07 }));
      for (let i = 0; i < 3; i++) swish(800, 1400, { at: 0.35 + i * 0.45, length: 0.4, gain: 0.04 }); // the wave
      tone(2093, { at: 0.72, length: 0.35, gain: 0.035 }); // the wink
    },
    sorry()     { tone(392, { length: 0.3, gain: 0.1 }); tone(311, { at: 0.2, length: 0.5, gain: 0.1 }); },
    dislike()   { tone(440, { to: 330, length: 0.6, gain: 0.07, type: "triangle", attack: 0.05 }); }, // a soft sigh
  };

  function fx(name) {
    if (!on || !ctx || document.hidden) return;
    const now = performance.now();
    if (now - (lastPlayed[name] ?? -1000) < 60) return;
    lastPlayed[name] = now;
    EFFECTS[name]();
  }

  /** Call when Emma changes pose. Searching keeps pinging until the next pose. */
  function pose(name) {
    clearInterval(pings);
    pings = undefined;
    if (EFFECTS[name]) fx(name);
    // One ping per swing of the lens. fx() stays silent while sound is off.
    if (name === "searching") pings = setInterval(() => fx("ping"), 1400);
  }

  function setLevel(param, value, seconds) {
    param.cancelScheduledValues(ctx.currentTime);
    param.setTargetAtTime(value, ctx.currentTime, seconds / 3);
  }

  /* ---------- On and off ---------- */
  function toggle() {
    on = !on;
    clearTimeout(suspendTimer);
    if (on) {
      if (!ctx) setUp();
      ctx.resume();
      setLevel(master.gain, VOLUME, 0.05);
      fx("on");
    } else {
      if (ctx) {
        setLevel(master.gain, 0, 0.15);
        suspendTimer = setTimeout(() => ctx.suspend(), 400);
      }
    }
    return on;
  }

  // Silence in a tab nobody is looking at.
  document.addEventListener("visibilitychange", () => {
    if (!ctx || !on) return;
    if (document.hidden) ctx.suspend(); else ctx.resume();
  });

  return { toggle, fx, pose };
}
