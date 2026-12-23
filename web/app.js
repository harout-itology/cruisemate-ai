"use strict";

/* ---------- Theme (runs before first paint) ---------- */
const root = document.documentElement;
const systemDark = matchMedia("(prefers-color-scheme: dark)");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

const store = {
  get() { try { return localStorage.getItem("theme"); } catch { return null; } },
  set(value) { try { localStorage.setItem("theme", value); } catch { /* private mode */ } },
};
/* This tab's conversation: kept across reloads, gone when the tab closes. */
const conversation = {
  load() { try { return JSON.parse(sessionStorage.getItem("chat")) ?? []; } catch { return []; } },
  save(turns) { try { sessionStorage.setItem("chat", JSON.stringify(turns)); } catch { /* private mode */ } },
};

function applyTheme() {
  root.dataset.theme = store.get() ?? (systemDark.matches ? "dark" : "light");
  document.querySelector('meta[name="theme-color"]').content = root.dataset.theme === "dark" ? "#040f16" : "#f2f8f8";
  document.getElementById("theme")?.setAttribute("aria-label", t(root.dataset.theme === "dark" ? "theme.toLight" : "theme.toDark"));
}
applyTheme();
systemDark.addEventListener("change", applyTheme);

/* ==========================================================================
   CHAT TRANSPORT
   The page only knows: `for await (const event of chatSSE(request, signal))`, where
   event is { text } for each piece of the answer, then one { final } at the end.

   chatSSE sends the question with the last few exchanges of this chat, so
   follow-ups such as "and how big are they?" make sense (api/ answers it):
     POST /api/chat   { "question": "...", "history": [{ "question": "...", "answer": "..." }] }
   and expects a text/event-stream reply:
     data: {"text": "Hello "}                     one per chunk
     event: done   data: {"answer_id": "...",     end of answer, all fields optional
                          "links": [{"kind": "line" | "ship", "name": "...", "url": "..."}],
                          "images":  [{"url": "...", "caption": "..."}],
                          "choices": {"prompt": "Choose a cruise line for a more accurate answer:",
                                      "options": [{"name": "...", "question": "..."}]}}
     event: error  data: {"message": "..."}
   The answer cites its passages as [2]; the page hides those numbers and shows
   the links (a cruise line's website or a ship's page) under the answer, then the
   choices as buttons: pressing one asks its question.
   A refusal (429, 422, 503...) may carry {"message": "..."}, which is shown as is.
   Thumbs go to POST /api/feedback  { "answer_id": "...", "rating": "up" | "down" }
   ========================================================================== */
const CHAT_URL = "/api/chat";
const FEEDBACK_URL = "/api/feedback";
const HISTORY_SENT = 5;     // earlier exchanges sent along with a question
const CHAT_MAX_TURNS = 50;  // after this many questions, the next one starts a new chat

/** An error whose message is written for visitors and safe to show. */
class VisibleError extends Error {}
const REFUSED = { 422: "refused.422", 429: "refused.429", 503: "refused.503" };

async function sendFeedback(answerId, rating) {
  const response = await fetch(FEEDBACK_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ answer_id: answerId, rating }),
  });
  if (!response.ok) throw new Error(`Feedback failed (${response.status})`);
}

async function* chatSSE({ question, history }, signal) {
  const response = await fetch(CHAT_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ question, history: history.slice(-HISTORY_SENT) }),
    signal,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    const message = typeof detail?.message === "string" ? detail.message : REFUSED[response.status] && t(REFUSED[response.status]);
    throw message ? new VisibleError(message) : new Error(`Chat request failed (${response.status})`);
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      // Hold back a trailing \r: its \n may be in the next chunk.
      const held = buffer.endsWith("\r") ? "\r" : "";
      const events = buffer.slice(0, buffer.length - held.length).replace(/\r\n?/g, "\n").split("\n\n");
      buffer = events.pop() + held;
      for (const raw of events) {
        let type = "message";
        const data = [];
        for (const line of raw.split("\n")) {
          if (line.startsWith("event:")) type = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
        }
        if (!data.length && type !== "done") continue;
        const payload = data.length ? JSON.parse(data.join("\n")) : {};
        if (type === "done") { yield { final: payload }; return; }
        if (type === "error") throw payload.message ? new VisibleError(payload.message) : new Error("The answer was interrupted");
        if (payload.text) yield { text: payload.text };
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
  throw new Error("The connection closed before the answer finished");
}

/* ==========================================================================
   MARKDOWN
   Builds DOM nodes and never uses innerHTML, so answers cannot inject markup.
   Supports paragraphs, headings, lists, **bold**, *italic*, `code`, links, images.
   ========================================================================== */
const INLINE = /!\[([^\]]*)\]\(((?:[^\s()]|\([^\s()]*\))+)\)|\[([^\]]+)\]\(((?:[^\s()]|\([^\s()]*\))+)\)|\*\*(.+?)\*\*|\*([^*\s][^*]*)\*|`([^`]+)`/g;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
function safeUrl(href) {
  try {
    const url = new URL(href, document.baseURI);
    return ["https:", "http:"].includes(url.protocol) ? url : null;
  } catch { return null; }
}
/* Every link to another site says it came from CruiseMate, so the cruise lines'
   analytics count our visitors. A utm_* value already in the address is kept. */
const UTM = { utm_source: "cruisemate", utm_medium: "referral", utm_campaign: "emma_chat" };
function tracked(url, content) {
  if (url.origin === location.origin) return url;
  const out = new URL(url);
  for (const [key, value] of Object.entries({ ...UTM, utm_content: content })) {
    if (!out.searchParams.has(key)) out.searchParams.set(key, value);
  }
  return out;
}
function inline(text) {
  const out = document.createDocumentFragment();
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    out.append(text.slice(last, m.index));
    last = m.index + m[0].length;
    const [whole, alt, src, label, href, bold, italic, code] = m;
    if (src) {
      const url = safeUrl(src);
      out.append(url ? el("img", { src: url.href, alt }) : alt);
    } else if (href) {
      const url = safeUrl(href);
      if (!url) { out.append(label); continue; }
      const link = el("a", { href: tracked(url, "answer").href }, inline(label));
      if (url.origin !== location.origin) Object.assign(link, { target: "_blank", rel: "noopener" });
      out.append(link);
    } else if (bold) out.append(el("strong", {}, inline(bold)));
    else if (italic) out.append(el("em", {}, inline(italic)));
    else if (code) out.append(el("code", {}, code));
    else out.append(whole);
  }
  out.append(text.slice(last));
  return out;
}

const LIST_ITEM = /^\s*(?:[-*]|(\d+)[.)])\s+(.*)$/;
const blockKind = (line) => {
  if (/^#{1,6}\s/.test(line)) return "heading";
  const item = line.match(LIST_ITEM);
  return item ? (item[1] ? "ol" : "ul") : "p";
};
/** Splits markdown into blocks: [{ kind, lines }]. */
function blocks(source) {
  const out = [];
  let current = null;
  for (const line of source.split("\n")) {
    if (!line.trim()) {
      // A blank line ends a paragraph, but list items may be separated by one.
      if (current?.kind === "p") current = null;
      continue;
    }
    const kind = blockKind(line);
    if (!current || kind !== current.kind || kind === "heading") out.push(current = { kind, lines: [] });
    current.lines.push(line);
  }
  return out;
}
function renderBlock({ kind, lines }) {
  if (kind === "heading") return el("h4", {}, inline(lines[0].replace(/^#+\s+/, "")));
  if (kind === "p") return el("p", {}, inline(lines.join(" ")));
  const list = el(kind);
  if (kind === "ol") list.start = Number(lines[0].match(LIST_ITEM)[1]);
  for (const line of lines) list.append(el("li", {}, inline(line.match(LIST_ITEM)[2])));
  return list;
}
/** While streaming, hide syntax that has not finished arriving yet. */
function tidyPartial(source) {
  const start = source.lastIndexOf("\n") + 1;
  let line = source.slice(start);
  line = line.replace(/!?\[[^\]]*(\]\([^)]*|\])?$/, "").replace(/^\s*([-*]|\d+[.)]?|#+)\s*$/, "");
  if ((line.match(/\*\*/g) ?? []).length % 2) line = line.endsWith("**") ? line.slice(0, -2) : `${line.trimEnd()}**`;
  return source.slice(0, start) + line;
}
/** The answer without its source numbers ([2], [1, 3]), including a half-streamed one at the end. */
const hideCitations = (text) => text.replace(/ ?\[\d+(?:\s*,\s*\d+)*\]/g, "").replace(/ ?\[[\d,\s]*$/, "");

/** Re-renders only the blocks that changed, so images and finished text stay put. */
function makeRenderer(target) {
  let drawn = [];
  return (source, finished) => {
    source = hideCitations(source);
    const next = blocks(finished ? source : tidyPartial(source));
    const keys = next.map((b) => b.kind + b.lines.join("\n"));
    let same = 0;
    while (same < keys.length && keys[same] === drawn[same]) same++;
    while (target.children.length > same) target.lastChild.remove();
    next.slice(same).forEach((b) => target.append(renderBlock(b)));
    drawn = keys;
  };
}

/* ---------- Emma's clips ----------
   Plays one clip at a time in `frame`, over the still photo already there. `rest`
   is the clip to play when another ends (null: show the still photo). Searching,
   talking and idle repeat until something else is asked for. */
const LOOPING = new Set(["idle", "searching", "talking"]);
function makeClips(frame, { rest }) {
  const videos = {};
  let playing = null, queued = null;

  function video(name) {
    if (!videos[name]) {
      const v = Object.assign(document.createElement("video"),
        { muted: true, playsInline: true, preload: "auto", disablePictureInPicture: true, src: `assets/emma/${name}.mp4` });
      v.dataset.name = name;
      v.setAttribute("aria-hidden", "true");
      v.addEventListener("ended", () => {
        if (v !== playing) return;
        const next = queued ?? (LOOPING.has(name) ? name : rest);
        if (next) play(next);
        else { v.classList.remove("on"); playing = null; }
      });
      frame.append(v);
      videos[name] = v;
    }
    return videos[name];
  }

  function play(name) {
    queued = null;
    const next = video(name);
    next.currentTime = 0;
    playing = next;
    next.play().then(() => {
      if (playing !== next) return;
      next.classList.add("on");
      for (const v of Object.values(videos)) if (v !== next) { v.classList.remove("on"); v.pause(); }
    }).catch(() => {}); // no autoplay (power saving, old browser): the still photo stays
  }

  // Nothing plays while she is out of sight.
  new IntersectionObserver(([entry]) => {
    if (!playing) return;
    if (entry.isIntersecting) playing.play().catch(() => {});
    else playing.pause();
  }).observe(frame);

  return {
    /** Start the current clip again: a video stops when its frame is moved in the page. */
    resume() { playing?.play().catch(() => {}); },
    /** Load these clips now, so they start at once when first shown. */
    warm(names) { if (!reducedMotion.matches && !navigator.connection?.saveData) names.forEach(video); },
    show(name) {
      if (reducedMotion.matches) return;
      const current = playing?.dataset.name;
      if (name === current) { queued = null; return; }
      // Back to rest: let the clip finish first; the fade covers the change.
      if (name === rest && current) { queued = name; return; }
      play(name);
    },
  };
}

/* ---------- Page ---------- */
document.addEventListener("DOMContentLoaded", async () => {
  await i18n.ready.catch((error) => console.error("i18n: could not load the texts", error));
  const $ = (id) => document.getElementById(id);
  const form = $("ask"), input = $("question"), submit = $("submit"), log = $("log"), status = $("status");

  i18n.apply(); // first, so the page shows its language as early as possible
  applyTheme(); // again, now that the button exists
  $("theme").addEventListener("click", () => {
    store.set(root.dataset.theme === "dark" ? "light" : "dark");
    applyTheme();
    sound.fx(root.dataset.theme);
  });

  // sound.js. Without it, or without Web Audio, the page works silently and the button is hidden.
  const canSound = typeof makeSound === "function" && "AudioContext" in window;
  const sound = canSound ? makeSound() : { toggle: () => false, fx() {}, pose() {} };
  $("sound").hidden = !canSound;
  $("sound").addEventListener("click", () => {
    $("sound").setAttribute("aria-checked", String(sound.toggle()));
  });

  const emma = makeEmma();
  let request = null; // AbortController while an answer is in progress
  let turns = conversation.load(); // [{ question, answer, answer_id, links?, sailings?, choices?, rating? }] of this chat, oldest first

  /* Asking */
  async function ask(question) {
    if (turns.length >= CHAT_MAX_TURNS) newChat(t("chat.full", { n: CHAT_MAX_TURNS }));
    const controller = request = new AbortController();
    setBusy(true);

    const entry = makeEntry(question);
    // Like a messaging app: the newest exchange goes at the bottom, and Emma moves
    // into its avatar (on the first question, out of the big picture at the top).
    showChat(() => { log.append(entry.node); emma.dock(entry.avatar); });
    toLatest();
    sound.fx("send");
    emma.set("searching");
    emma.say(t("chat.looking"));
    status.textContent = t("chat.lookingStatus");

    let answer = "";
    let final = {};
    let failure = null;
    try {
      const history = turns.map(({ question, answer }) => ({ question, answer }));
      for await (const event of chatSSE({ question, history }, controller.signal)) {
        if (event.final) { final = event.final; break; }
        if (!answer) { emma.set("talking"); emma.say(""); entry.start(); }
        answer += event.text;
        entry.draw(answer, false);
      }
      if (!answer) throw new Error("The answer was empty");
    } catch (error) {
      if (!controller.signal.aborted) failure = error;
      if (failure && !(failure instanceof VisibleError)) console.error(failure);
    }

    const stopped = controller.signal.aborted;
    const problem = failure && (failure instanceof VisibleError ? failure.message : t("chat.failed"));
    entry.finish(answer, { stopped, final, problem, retry: () => { entry.node.remove(); ask(question); } });
    status.textContent = problem ? problem : stopped ? t("chat.stopped") : t("chat.says", { text: entry.text() });

    if (!failure && !stopped) {
      turns.push({ question, answer, answer_id: final.answer_id, links: final.links, sailings: final.sailings,
                   choices: final.choices });
      conversation.save(turns);
    }
    request = null;
    setBusy(false);
    if (failure) emma.set("sorry", 2600);
    else if (stopped) { sound.fx("stop"); emma.set("idle"); }
    else emma.set("delight", 3000);
    emma.say(failure ? t("chat.sorry") : "", 2600);
  }

  /** Forget this chat: the answers on the page and what is sent with the next question. */
  function newChat(note) {
    turns = [];
    conversation.save(turns);
    log.replaceChildren();
    log.hidden = true;
    document.body.classList.remove("has-chat");
    emma.undock();
    emma.set("idle");
    status.textContent = note;
  }

  /** Shows the conversation instead of the welcome. The first time, Emma shrinks
      from the big picture into the answer's avatar (where the browser can animate it). */
  function showChat(change) {
    const first = log.hidden;
    const apply = () => { log.hidden = false; document.body.classList.add("has-chat"); change(); };
    if (first && document.startViewTransition && !reducedMotion.matches) document.startViewTransition(apply);
    else apply();
  }

  /** After a reload, show this tab's earlier answers again. */
  function restore() {
    if (!turns.length) return;
    log.hidden = false;
    document.body.classList.add("has-chat");
    let entry;
    for (const { question, answer, answer_id, links, sailings, choices, rating } of turns) {
      entry = makeEntry(question);
      entry.finish(answer, { stopped: false, final: { answer_id, links, sailings, choices, rating }, problem: null });
      log.append(entry.node);
    }
    emma.dock(entry.avatar);
    toLatest(false);
  }

  function setBusy(busy) {
    form.classList.toggle("busy", busy);
    submit.querySelector("span").textContent = t(busy ? "ask.stop" : "ask.submit");
  }

  function makeEntry(question) {
    const avatar = emma.face();
    // dir="auto": an answer keeps its own direction, so English under the Arabic page still reads left to right.
    const body = el("div", { className: "md", dir: "auto" });
    const waiting = el("div", { className: "waiting" });
    waiting.innerHTML = '<svg viewBox="0 0 60 20" aria-hidden="true"><path d="M-10 10q5-7 10 0t10 0 10 0 10 0 10 0 10 0 10 0 10 0"/></svg><span></span>';
    waiting.querySelector("span").textContent = t("chat.checking");
    body.append(waiting);
    // The visitor's question on one side, Emma's answer on the other (sides swap for Arabic).
    const mine = el("div", { className: "msg mine" }, el("h2", { className: "said", dir: "auto" }, question), guestAvatar());
    const reply = el("div", { className: "msg emma" }, avatar, body);
    const article = el("article", {}, mine, reply);
    article.setAttribute("aria-busy", "true");
    const node = el("li", { className: "qa live" }, article);
    const draw = makeRenderer(body);
    return {
      node, draw, avatar,
      text: () => body.textContent,
      start() { waiting.remove(); node.classList.add("streaming"); },
      finish(answer, { stopped, final, problem, retry }) {
        waiting.remove();
        node.classList.remove("live", "streaming");
        article.setAttribute("aria-busy", "false");
        if (answer) draw(answer, true);
        if (stopped) body.append(el("p", { className: "note" }, t("chat.stoppedNote")));
        for (const { url, caption = "" } of final.images ?? []) {
          const src = safeUrl(url);
          if (src) body.append(el("figure", {}, el("img", { src: src.href, alt: caption }), el("figcaption", { className: "note" }, caption)));
        }
        if (final.sailings?.length) body.append(sailingList(final.sailings));
        if (final.links?.length) body.append(linkList(final.links));
        if (final.choices?.options?.length) body.append(choiceList(final.choices));
        if (final.answer_id) body.append(feedbackRow(final.answer_id, final.rating, avatar));
        if (problem) {
          const again = el("button", { type: "button", className: "retry" }, t("chat.retry"));
          again.addEventListener("click", () => { if (!request) retry(); });
          body.append(el("p", { className: "error-text" }, problem), again);
        }
      },
    };
  }

  /** The visitor's avatar: a red-and-white life ring with a small figure. */
  const GUEST = '<svg viewBox="0 0 40 40"><circle class="ring-white" cx="20" cy="20" r="16"/><circle class="ring-red" cx="20" cy="20" r="16"/>'
    + '<circle class="ring-edge" cx="20" cy="20" r="19.400"/><circle class="ring-hole" cx="20" cy="20" r="12.400"/>'
    + '<g class="ring-figure"><circle cx="20" cy="17.300" r="2.900"/><path d="M14.800 26.200a5.200 5.200 0 0 1 10.400 0"/></g></svg>';
  function guestAvatar() {
    const span = el("span", { className: "avatar guest" });
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = GUEST;
    return span;
  }

  /* Scrolling, like a chat app: while an answer arrives the view follows it, unless
     the visitor scrolls up to read; then an arrow offers the way back down. */
  const thread = $("thread"), toBottom = $("to-bottom");
  let following = true;
  const atBottom = () => thread.scrollHeight - thread.scrollTop - thread.clientHeight < 48;
  function toLatest(smooth = true) {
    following = true;
    thread.scrollTo({ top: thread.scrollHeight, behavior: smooth && !reducedMotion.matches ? "smooth" : "auto" });
  }
  // Only the visitor stops the following (wheel, touch, keys): the page's own smooth
  // scroll passes through "not at the bottom" too, and must not count as leaving it.
  const leave = () => { following = false; };
  thread.addEventListener("wheel", (event) => { if (event.deltaY < 0) leave(); }, { passive: true });
  thread.addEventListener("touchmove", leave, { passive: true });
  thread.addEventListener("keydown", (event) => { if (["ArrowUp", "PageUp", "Home"].includes(event.key)) leave(); });
  thread.addEventListener("scroll", () => {
    if (atBottom()) following = true;
    toBottom.hidden = following || log.hidden;
  }, { passive: true });
  // The answer grows (text, pictures, buttons): keep its newest line in view.
  new ResizeObserver(() => {
    if (log.hidden) return; // the welcome stays at its top
    if (following) thread.scrollTop = thread.scrollHeight;
    else toBottom.hidden = log.hidden;
  }).observe(log);
  toBottom.addEventListener("click", () => { sound.fx("tap"); toLatest(); });

  /** The sailings Emma found, as cards: ship photo, name, ship, dates, ports, the
      "from" price and a Book link. Everything comes from the database as it is. */
  function sailingList(sailings) {
    const locale = i18n.languages[i18n.lang]?.html ?? i18n.lang;
    const day = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
    const usd = new Intl.NumberFormat(locale, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
    const date = (iso) => new Date(`${iso}T00:00:00Z`);
    const list = el("ul", { className: "sailings" });
    for (const s of sailings) {
      if (!s?.name) continue;
      const stops = (s.itinerary ?? []).map(({ port, days }) =>
        days === 2 ? `${port} (${t("sailing.overnight")})` : days > 2 ? `${port} (${t("sailing.nights", { n: days - 1 })})` : port);
      const price = s.price
        ? el("p", { className: "price" }, t("sailing.from", { price: usd.format(Number(s.price)) }),
            s.per_night ? el("small", { className: "per-night" }, " · ", t("sailing.perNight", { price: usd.format(Number(s.per_night)) })) : "")
        : el("p", { className: "price none" }, t("sailing.noPrice"));
      const text = el("div", { className: "sailing-text" },
        el("h4", { dir: "auto" }, s.name),
        el("p", { className: "meta", dir: "auto" }, s.ship ?? "", s.line ? el("span", { className: "line-name" }, " · ", s.line) : ""),
        el("p", { className: "meta" }, `${day.format(date(s.start))} · ${t("sailing.nights", { n: s.nights })}`),
        stops.length ? el("p", { className: "route", dir: "ltr" }, stops.join(" → ")) : "");
      // The price, and the Book link at the end of the same row.
      const foot = el("div", { className: "sailing-foot" }, price);
      const link = (s.links ?? []).map((l) => ({ ...l, href: l.url && safeUrl(l.url) })).find((l) => l.href);
      if (link) {
        const label = link.kind === "book" ? t("sailing.book") : link.kind === "ship" ? t("sailing.ship") : t("sailing.line");
        foot.append(el("a", { className: "book", href: tracked(link.href, "sailing").href, target: "_blank", rel: "noopener" }, label, " ↗"));
      }
      text.append(foot);
      const src = s.image && safeUrl(s.image);
      const photo = src ? el("img", { src: src.href, alt: s.ship ?? "", loading: "lazy", decoding: "async" }) : null;
      photo?.addEventListener("error", () => photo.remove());
      list.append(el("li", { className: "sailing" }, photo ?? "", text));
    }
    // The cards follow the page's language, not the answer's: names and ports keep their own direction.
    return el("div", { className: "sailing-cards", dir: document.documentElement.dir || "ltr" },
      list, el("p", { className: "note" }, t("sailing.note")));
  }

  /** "More: Icon of the Seas page ↗ · Royal Caribbean website ↗" */
  function linkList(links) {
    const list = el("ul");
    for (const { kind, name, url } of links) {
      const href = url && safeUrl(url);
      if (!href || !name) continue;
      const label = t(kind === "ship" ? "links.ship" : "links.line", { name });
      list.append(el("li", {}, el("a", { href: tracked(href, kind === "ship" ? "ship" : "line").href, target: "_blank", rel: "noopener" }, label, " ↗")));
    }
    return el("div", { className: "sources" }, t("links.more"), list);
  }

  /** "Choose a cruise line for a more accurate answer:" and a button for each. */
  function choiceList({ prompt, options }) {
    const list = el("ul");
    for (const { name, question } of options) {
      if (!name || !question) continue;
      const button = el("button", { type: "button" }, name);
      button.addEventListener("click", () => { if (!request) { sound.fx("tap"); ask(question); } });
      list.append(el("li", {}, button));
    }
    return el("div", { className: "choices" }, el("p", {}, prompt), list);
  }

  const thanks = (rating) => t(rating === "up" ? "feedback.thanksUp" : "feedback.thanksDown");

  /** Thumbs for one answer. saved: the rating given before a reload, if any. */
  function feedbackRow(answerId, saved, avatar) {
    const label = el("span", {}, saved ? thanks(saved) : t("feedback.ask"));
    const row = el("div", { className: "feedback" }, label);
    for (const [rating, name] of [["up", t("feedback.up")], ["down", t("feedback.down")]]) {
      const button = el("button", { type: "button", className: rating });
      button.setAttribute("aria-label", name);
      button.setAttribute("aria-pressed", String(rating === saved));
      button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 11v9H4v-9zM7 11l4-8c1.700 0 2.800 1.300 2.500 3L13 9h5.500c1.300 0 2.200 1.200 1.900 2.400l-1.700 7c-.2.900-1 1.600-2 1.600H7"/></svg>';
      button.addEventListener("click", async () => {
        sound.fx("tap");
        try {
          await sendFeedback(answerId, rating);
          row.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
          label.textContent = thanks(rating);
          const turn = turns.find((t) => t.answer_id === answerId);
          if (turn) { turn.rating = rating; conversation.save(turns); } // keep it across reloads
          if (!request) emma.react(avatar, rating === "up" ? "delight" : "dislike"); // beside the answer rated
        } catch {
          label.textContent = t("feedback.failed");
        }
        status.textContent = label.textContent;
      });
      row.append(button);
    }
    return row;
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (request) return request.abort();
    const question = input.value.trim();
    if (!question) {
      form.classList.remove("nudge");
      void form.offsetWidth; // restart the animation
      form.classList.add("nudge");
      sound.fx("nudge");
      emma.say(t("chat.empty"), 2200);
      status.textContent = t("chat.empty");
      return input.focus();
    }
    input.value = "";
    fitInput();
    if (matchMedia("(hover: none)").matches) input.blur(); // put the phone keyboard away
    ask(question);
  });

  // The logo starts a new chat, like opening a fresh page.
  $("brand").addEventListener("click", (event) => {
    event.preventDefault();
    if (request) request.abort();
    sound.fx("tap");
    if (turns.length || !log.hidden) newChat(t("chat.newStarted"));
    input.value = "";
    fitInput();
    input.focus();
  });

  /* Links written in the page itself, like GitHub in the footer. */
  for (const a of document.querySelectorAll('a[href^="http"]')) a.href = tracked(new URL(a.href), "footer").href;

  /* Privacy: a popup over the page. A click outside it closes it too. */
  const privacy = $("privacy");
  $("privacy-open").addEventListener("click", () => { sound.fx("tap"); privacy.showModal(); });
  $("privacy-close").addEventListener("click", () => privacy.close());
  privacy.addEventListener("click", (event) => { if (event.target === privacy) privacy.close(); });
  /* Language: with two, a button offering the other one ("Русский"); with more, a menu. */
  const codes = Object.keys(i18n.languages);
  let switcher = $("lang");
  let picker = switcher;
  if (codes.length > 2) {
    // The pill shows only the short code ("EN"); the real menu lies invisibly on top
    // of it, so a click opens the native list with the languages' full names.
    const menu = el("select", { id: "lang" });
    for (const code of codes) menu.append(el("option", { value: code, lang: i18n.languages[code].html }, i18n.languages[code].name));
    picker = el("span", { className: "lang lang-pick" }, el("span", { className: "lang-code" }), menu);
    picker.firstChild.setAttribute("aria-hidden", "true");
    switcher.replaceWith(picker);
    switcher = menu;
    switcher.addEventListener("change", () => switchTo(switcher.value));
  } else {
    switcher.addEventListener("click", () => switchTo(codes.find((code) => code !== i18n.lang)));
  }
  picker.hidden = codes.length < 2;
  showLanguage();

  async function switchTo(code) {
    if (request) { showLanguage(); return; } // an answer is arriving in the current language
    sound.fx("tap");
    await i18n.set(code);
    showLanguage();
    log.replaceChildren();
    restore(); // the answers' buttons and notes, in the new language
  }
  /** The page's texts in its language, and the switcher showing it. */
  function showLanguage() {
    i18n.apply();
    if (switcher.tagName === "SELECT") {
      switcher.value = i18n.lang;
      switcher.setAttribute("aria-label", t("lang.menu"));
      switcher.previousSibling.textContent = i18n.languages[i18n.lang].short;
    } else {
      const other = i18n.languages[codes.find((code) => code !== i18n.lang)];
      if (other) {
        switcher.replaceChildren(el("span", { className: "long" }, other.name), el("span", { className: "short" }, other.short));
        switcher.lang = other.html;
      }
    }
    setBusy(Boolean(request));
    applyTheme();
  }

  restore();
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (!request) form.requestSubmit(); // while busy, keep the draft and do nothing
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-ask]");
    if (button && !request) ask(button.dataset.ask);
  });

  function fitInput() {
    input.style.height = "";
    if (input.scrollHeight > input.clientHeight) input.style.height = `${input.scrollHeight}px`;
  }

  /* Emma reacts to the question box */
  input.addEventListener("input", () => {
    fitInput();
    sound.fx("type");
    if (request) return;
    emma.set("listening", 1800);
  });
  input.addEventListener("focus", () => { if (!request) emma.set("listening", 1500); });

  submit.addEventListener("pointerenter", () => { if (!request) emma.set("ready"); });
  submit.addEventListener("pointerleave", () => { if (!request) emma.set("idle"); });
  for (const button of document.querySelectorAll("[data-ask]")) {
    button.addEventListener("pointerenter", (event) => {
      if (event.pointerType === "mouse") sound.fx("hover");
      if (!request) emma.set("listening", 1400);
    });
  }

  /* ---------- Emma ----------
     One photo and one short clip per situation, in assets/emma/. Every clip starts
     on that photo (idle, searching and the wave also end on it), so one can follow
     another smoothly: a new situation fades its clip in at once, while going back
     to idle waits for the playing clip to end. With reduced motion she stays a
     still photo.
     Before the first question she is the big picture at the top; after it, the
     same frame (photo and clips) moves into the avatar beside the newest answer,
     and earlier answers keep a still photo. */
  function makeEmma() {
    const button = $("emma"), bubble = $("bubble"), stage = button.closest(".stage"), frame = $("emma-frame");
    // "dislike": a thumbs down, her little sad face.
    const CLIP = { idle: "idle", listening: "listening", ready: "listening", searching: "searching",
                   talking: "talking", delight: "delight", sorry: "sorry", dislike: "dislike" };
    let state = "idle", backToIdle, hideBubble, quip = 0;
    // In a chat, her avatar grows for these moments (styles.css, .reacting); while she
    // talks, listens or rests it stays small, so it never covers the answer being read.
    // A finished answer's wave stays small: she has just grown while looking it up.
    const GROWS = new Set(["searching", "sorry"]);
    const clips = makeClips(frame, { rest: "idle" });
    clips.show("idle");
    addEventListener("load", () => setTimeout(() => clips.warm(Object.values(CLIP)), 1500), { once: true });

    const still = () => el("img", { className: "face", src: "assets/emma/emma.jpg", alt: "", width: 720, height: 720, loading: "lazy" });

    const api = {
      /** Change situation. With `ms`, drift back to idle afterwards. `grow`: show her big. */
      set(next, ms, grow = GROWS.has(next)) {
        clearTimeout(backToIdle);
        if (next !== state) sound.pose(next);
        state = next;
        stage.dataset.emma = state;
        document.body.dataset.emma = state;
        document.body.classList.toggle("reacting", grow);
        clips.show(CLIP[state] ?? "idle");
        if (ms) backToIdle = setTimeout(() => api.set("idle"), ms);
      },
      say(text, ms) {
        clearTimeout(hideBubble);
        if (text) { bubble.textContent = text; sound.fx("bubble"); }
        bubble.classList.toggle("on", Boolean(text));
        if (text && ms) hideBubble = setTimeout(() => bubble.classList.remove("on"), ms);
      },
      /** An avatar for an answer: a still photo until Emma docks in it. */
      face() {
        const span = el("span", { className: "avatar emma-face" }, still());
        span.setAttribute("aria-hidden", "true");
        return span;
      },
      /** Move the live Emma into this answer's avatar; the one she leaves keeps a still photo. */
      dock(avatar) {
        const old = frame.parentElement;
        if (old === avatar) return;
        if (old?.classList.contains("avatar")) old.append(still());
        avatar.replaceChildren(frame);
        clips.resume();
      },
      /** A reaction to a rating: Emma moves to that answer, and her avatar grows for a
          moment to show her whole picture (the wave, the sad face), then settles back. */
      react(avatar, next) {
        api.dock(avatar);
        api.set(next, 4200, true); // a rating always shows her big
      },
      /** Back to the big picture at the top (a new chat). */
      undock() {
        const old = frame.parentElement;
        if (old?.classList.contains("avatar")) old.append(still());
        button.append(frame);
        clips.resume();
      },
    };

    const greet = () => {
      if (request) return;
      api.set("delight", 2600);
      const quips = t("emma.quips");
      api.say(quips[quip++ % quips.length], 2600);
    };
    button.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") greet(); });
    button.addEventListener("click", greet);

    return api;
  }
});
