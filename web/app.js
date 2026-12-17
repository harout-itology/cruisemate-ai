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
  document.querySelector('meta[name="theme-color"]').content = root.dataset.theme === "dark" ? "#071720" : "#f2f8f8";
  document.getElementById("theme")?.setAttribute("aria-label", `Switch to ${root.dataset.theme === "dark" ? "light" : "dark"} mode`);
}
applyTheme();
systemDark.addEventListener("change", applyTheme);

/* ==========================================================================
   CHAT TRANSPORT
   The page only knows: `for await (const event of chat(request, signal))`, where
   event is { text } for each piece of the answer, then one { final } at the end.

   chatSSE sends the question with the last few exchanges of this chat, so
   follow-ups such as "and how big are they?" make sense (api/ answers it):
     POST /api/chat   { "question": "...", "history": [{ "question": "...", "answer": "..." }] }
   and expects a text/event-stream reply:
     data: {"text": "Hello "}                     one per chunk
     event: done   data: {"answer_id": "...",     end of answer, all fields optional
                          "sources": [{"n": 2, "title": "...", "detail": "page 4", "url": "..."}],
                          "images":  [{"url": "...", "caption": "..."}]}
     event: error  data: {"message": "..."}
   A source's n is the number the answer cites it by, as [2].
   A refusal (429, 422, 503...) may carry {"message": "..."}, which is shown as is.
   Thumbs go to POST /api/feedback  { "answer_id": "...", "rating": "up" | "down" }
   Set USE_MOCK to true to try the page without the API (sample answers).
   ========================================================================== */
const USE_MOCK = false;
const CHAT_URL = "/api/chat";
const FEEDBACK_URL = "/api/feedback";
const HISTORY_SENT = 5;     // earlier exchanges sent along with a question
const CHAT_MAX_TURNS = 10;  // after this many questions, the next one starts a new chat
const chat = USE_MOCK ? chatMock : chatSSE;

/** An error whose message is written for visitors and safe to show. */
class VisibleError extends Error {}
const REFUSALS = {
  422: "Please shorten your question.",
  429: "Too many questions. Try again in a minute.",
  503: "Busy right now. Try again shortly.",
};

async function sendFeedback(answerId, rating) {
  if (USE_MOCK) return;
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
    const message = typeof detail?.message === "string" ? detail.message : REFUSALS[response.status];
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

/* ---------- Mock answers ---------- */
const MOCK_ANSWERS = [
  {
    match: /\bprices?\b|\bcosts?\b|how much|\bfares?\b|availab|sailings?\b|\bbook(ing)?\b|\bdeals?\b/i,
    text: "I can't check sailings or prices yet. I can tell you about ships, cabins and decks.",
  },
  {
    match: /\bdecks?\b|midship|seasick|motion|quiet|location/i,
    text: `For the smoothest ride, choose a cabin **low and in the middle of the ship**. A ship pivots around its centre, so that spot moves least.

A few things to check on the deck plan:

- **Above you:** avoid cabins under the pool deck, buffet or gym. Chairs scrape early in the morning.
- **Below you:** theatres and nightclubs can be heard through the floor until late.
- **Aft cabins** often have great wake views, but you may feel engine vibration.
- **Forward cabins** feel the most up-and-down movement.

The quietest choice is a deck with **cabins above and cabins below**.`,
    images: [{ url: "assets/cabin-location.svg", caption: "Side view of a ship. The lower, central cabins move least." }],
    sources: [{ title: "deck-guide.pdf", detail: "page 3" }],
  },
  {
    match: /categor|inside|interior|ocean ?view|balcony|suite|cabins?\b|stateroom/i,
    text: `Most cruise lines sell four main cabin categories, from lowest to highest price:

1. **Inside:** no window. The best value, and very dark for sleeping.
2. **Oceanview:** a window or porthole that usually does not open.
3. **Balcony:** a private outdoor space with a door. Popular for scenic routes such as Alaska and Norway.
4. **Suite:** more room, plus extras such as priority boarding or a private lounge.

Within each category, the price also changes with **deck and position**. A *guarantee* fare costs less, but the cruise line picks your exact cabin.

**My tip:** on a port-heavy trip you will be out all day, so an inside cabin can be a smart saving.`,
    sources: [{ title: "cabin-categories.html", detail: "Overview" }],
  },
  {
    match: /\blines?\b|famil|kids|children|first.?time|carnival|norwegian|disney|\bmsc\b|celebrity|princess|viking/i,
    text: `It depends on who is travelling. Here is a quick way to narrow it down:

- **Families:** [Royal Caribbean](https://www.royalcaribbean.com) for water slides and big shows, or [Disney Cruise Line](https://disneycruise.disney.go.com) for younger children.
- **Relaxed and good value:** [Carnival](https://www.carnival.com) and [MSC Cruises](https://www.msccruises.com).
- **Flexible dining:** [Norwegian](https://www.ncl.com), which has no fixed dinner times.
- **Calmer and more polished:** Celebrity, Princess and Holland America.
- **Adults only:** Viking and Virgin Voyages, both 18 and over.

For a first cruise with kids, I would start with **Royal Caribbean or Disney** and compare the kids' club ages and hours.

How old are the youngest travellers in your group?`,
    sources: [{ title: "cruise-lines.xlsx", detail: "Lines" }, { title: "first-cruise-faq.pdf", detail: "page 2" }],
  },
  {
    match: /\bships?\b|icon|biggest|largest|oasis|utopia/i,
    text: `**Icon of the Seas** is one of the largest cruise ships in the world. It joined Royal Caribbean in January 2024.

- **Size:** about 248,663 gross tons
- **Length:** about 1,196 feet (365 metres)
- **Guests:** 5,610 with two people per cabin, and more when full
- **Decks:** 20

The ship is split into eight "neighborhoods", so it feels less crowded than the numbers suggest. *Surfside* is built for young families, and *The Hideaway* is an adults-only pool area.

A ship this size can only visit ports with large piers. If you want small harbours, look for a ship with **under 1,000 guests**.

See the fleet on the [Royal Caribbean website](https://www.royalcaribbean.com/cruise-ships).`,
    sources: [{ title: "ship-facts.xlsx", detail: "Ships" }],
  },
];
const MOCK_FALLBACK = `I don't have a sample answer for that one yet. This preview knows a few topics:

- **Cruise lines**, such as "Which line is best for families?"
- **Ships**, such as "How big is Icon of the Seas?"
- **Cabin categories**, such as "Is a balcony worth it?"
- **Decks and cabin location**, such as "Which deck is best if I get seasick?"`;

async function* chatMock({ question }, signal) {
  const { text, sources, images } = MOCK_ANSWERS.find((a) => a.match.test(question)) ?? { text: MOCK_FALLBACK };
  await sleep(2200, signal);
  for (const word of text.match(/\S+\s*/g)) {
    yield { text: word };
    await sleep(28 + Math.random() * 45, signal);
  }
  yield { final: { answer_id: `sample-${Date.now()}`, sources, images } };
}

function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    const stop = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => { signal?.removeEventListener("abort", stop); resolve(); }, ms);
    if (signal?.aborted) stop();
    else signal?.addEventListener("abort", stop, { once: true });
  });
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
      const link = el("a", { href: url.href }, inline(label));
      if (url.origin !== location.origin) Object.assign(link, { target: "_blank", rel: "noopener noreferrer" });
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
/** Re-renders only the blocks that changed, so images and finished text stay put. */
function makeRenderer(target) {
  let drawn = [];
  return (source, finished) => {
    const next = blocks(finished ? source : tidyPartial(source));
    const keys = next.map((b) => b.kind + b.lines.join("\n"));
    let same = 0;
    while (same < keys.length && keys[same] === drawn[same]) same++;
    while (target.children.length > same) target.lastChild.remove();
    next.slice(same).forEach((b) => target.append(renderBlock(b)));
    drawn = keys;
  };
}

/* ---------- Emma's mouth: 0 = closed smile, 1 = wide open ---------- */
function shapeMouth(scope, open) {
  const y = (base, travel) => (base + travel * open).toFixed(1);
  const parts = {
    "m-in": `M-61 142C-42 153-18 159 0 158 18 159 42 153 61 142 50 ${y(158, 22)} 28 ${y(162, 36)} 0 ${y(162, 36)}-28 ${y(162, 36)}-50 ${y(158, 22)}-61 142z`,
    "m-teeth": `M-52 147C-36 154-16 159 0 158 16 159 36 154 52 147 42 ${y(156, 13)} 24 ${y(160, 16)} 0 ${y(160, 16)}-24 ${y(160, 16)}-42 ${y(156, 13)}-52 147z`,
    "m-low": `M-61 142C-48 ${y(157, 21)}-26 ${y(161, 34)} 0 ${y(161, 34)} 26 ${y(161, 34)} 48 ${y(157, 21)} 61 142 54 ${y(166, 22)} 34 ${y(188, 31)} 0 ${y(188, 31)}-34 ${y(188, 31)}-54 ${y(166, 22)}-61 142z`,
    "m-shine": `M-18 ${y(171, 32)}C-6 ${y(174, 32)} 6 ${y(174, 32)} 18 ${y(171, 32)}`,
  };
  for (const [name, d] of Object.entries(parts)) scope.querySelectorAll(`.${name}`).forEach((part) => part.setAttribute("d", d));
}

/* ---------- Page ---------- */
document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const form = $("ask"), input = $("question"), submit = $("submit"), log = $("log"), status = $("status");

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
  document.querySelector(".p-ship").addEventListener("animationiteration", () => {
    if (!request) sound.fx("horn"); // another ship sails into view
  });

  const emma = makeEmma();
  let request = null; // AbortController while an answer is in progress
  let turns = conversation.load(); // [{ question, answer, answer_id, sources?, rating? }] of this chat, oldest first

  /* Asking */
  async function ask(question) {
    if (turns.length >= CHAT_MAX_TURNS) newChat(`That was ${CHAT_MAX_TURNS} questions, so this one starts a new chat.`);
    const controller = request = new AbortController();
    setBusy(true);
    $("answers").hidden = false;
    $("preview-note").hidden = !USE_MOCK;
    document.body.classList.add("has-chat");
    window.scrollTo({ top: 0, behavior: reducedMotion.matches ? "auto" : "smooth" });

    const entry = makeEntry(question);
    log.prepend(entry.node); // newest first, right under the question box
    sound.fx("send");
    emma.set("searching");
    emma.say("Let me look that up…");
    status.textContent = "Emma is looking for an answer.";

    let answer = "";
    let final = {};
    let failure = null;
    try {
      const history = turns.map(({ question, answer }) => ({ question, answer }));
      for await (const event of chat({ question, history }, controller.signal)) {
        if (event.final) { final = event.final; break; }
        if (!answer) { emma.set("talking"); emma.say(""); entry.start(); }
        answer += event.text;
        entry.draw(answer, false);
        emma.speak();
      }
      if (!answer) throw new Error("The answer was empty");
    } catch (error) {
      if (!controller.signal.aborted) failure = error;
      if (failure && !(failure instanceof VisibleError)) console.error(failure);
    }

    const stopped = controller.signal.aborted;
    const problem = failure && (failure instanceof VisibleError ? failure.message : "Sorry, I could not finish that answer.");
    entry.finish(answer, { stopped, final, problem, retry: () => { entry.node.remove(); ask(question); } });
    status.textContent = problem ? problem : stopped ? "Stopped." : `Emma says: ${entry.text()}`;

    if (!failure && !stopped) {
      turns.push({ question, answer, answer_id: final.answer_id, sources: final.sources });
      conversation.save(turns);
    }
    request = null;
    setBusy(false);
    if (failure) emma.set("sorry", 2600);
    else if (stopped) { sound.fx("stop"); emma.set("idle"); }
    else emma.set("delight", 1500);
    emma.say(failure ? "Sorry about that." : "", 2600);
  }

  /** Forget this chat: the answers on the page and what is sent with the next question. */
  function newChat(note) {
    turns = [];
    conversation.save(turns);
    log.replaceChildren();
    $("answers").hidden = true;
    document.body.classList.remove("has-chat");
    status.textContent = note;
  }

  /** After a reload, show this tab's earlier answers again. */
  function restore() {
    if (!turns.length) return;
    $("answers").hidden = false;
    document.body.classList.add("has-chat");
    for (const { question, answer, answer_id, sources, rating } of turns) {
      const entry = makeEntry(question);
      entry.finish(answer, { stopped: false, final: { answer_id, sources, rating }, problem: null });
      log.prepend(entry.node);
    }
  }

  function setBusy(busy) {
    form.classList.toggle("busy", busy);
    submit.querySelector("span").textContent = busy ? "Stop" : "Submit";
  }

  function makeEntry(question) {
    const face = emma.face();
    const body = el("div", { className: "md" });
    const waiting = el("div", { className: "waiting" });
    waiting.innerHTML = '<svg viewBox="0 0 60 20" aria-hidden="true"><path d="M-10 10q5-7 10 0t10 0 10 0 10 0 10 0 10 0 10 0 10 0"/></svg><span>Checking the guides…</span>';
    body.append(waiting);
    const article = el("article", {}, el("h3", {}, question), el("div", { className: "reply" }, face, body));
    article.setAttribute("aria-busy", "true");
    const node = el("li", { className: "qa live" }, article);
    const draw = makeRenderer(body);
    return {
      node, draw,
      text: () => body.textContent,
      start() { waiting.remove(); node.classList.add("streaming"); },
      finish(answer, { stopped, final, problem, retry }) {
        waiting.remove();
        node.classList.remove("live", "streaming");
        node.dataset.emma = "idle";
        article.setAttribute("aria-busy", "false");
        if (answer) draw(answer, true);
        if (stopped) body.append(el("p", { className: "note" }, "You stopped this answer."));
        for (const { url, caption = "" } of final.images ?? []) {
          const src = safeUrl(url);
          if (src) body.append(el("figure", {}, el("img", { src: src.href, alt: caption }), el("figcaption", { className: "note" }, caption)));
        }
        if (final.sources?.length) body.append(sourceList(final.sources));
        if (final.answer_id) body.append(feedbackRow(final.answer_id, final.rating));
        if (problem) {
          const again = el("button", { type: "button", className: "retry" }, "Try again");
          again.addEventListener("click", () => { if (!request) retry(); });
          body.append(el("p", { className: "error-text" }, problem), again);
        }
      },
    };
  }

  function sourceList(sources) {
    const list = el("ul");
    for (const { n, title, detail, url } of sources) {
      const href = url && safeUrl(url);
      const name = href ? el("a", { href: href.href, target: "_blank", rel: "noopener noreferrer" }, title) : title;
      list.append(el("li", {}, Number.isInteger(n) ? `[${n}] ` : "", name, detail ? `, ${detail}` : ""));
    }
    return el("div", { className: "sources" }, sources.length > 1 ? "Sources: " : "Source: ", list);
  }

  const thanks = (rating) => (rating === "up" ? "Thanks, glad it helped." : "Thanks, I'll use that to improve.");

  /** Thumbs for one answer. saved: the rating given before a reload, if any. */
  function feedbackRow(answerId, saved) {
    const label = el("span", {}, saved ? thanks(saved) : "Was this helpful?");
    const row = el("div", { className: "feedback" }, label);
    for (const [rating, name] of [["up", "Yes, helpful"], ["down", "No, not helpful"]]) {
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
          if (rating === "up" && !request) emma.set("delight", 1500);
        } catch {
          label.textContent = "That did not go through. Please try again.";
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
      emma.say("Type a question first.", 2200);
      status.textContent = "Type a question first.";
      return input.focus();
    }
    input.value = "";
    fitInput();
    if (matchMedia("(hover: none)").matches) input.blur(); // put the phone keyboard away
    ask(question);
  });

  $("new-chat").addEventListener("click", () => {
    if (request) request.abort();
    sound.fx("tap");
    newChat("Started a new chat.");
    input.focus();
  });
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
  const ruler = document.createElement("canvas").getContext("2d");
  function watchCaret() {
    const style = getComputedStyle(input);
    ruler.font = `${style.fontSize} ${style.fontFamily}`;
    const line = input.value.slice(0, input.selectionStart).split("\n").pop();
    const width = input.clientWidth;
    const x = (ruler.measureText(line).width % width) / width; // 0 = left edge, 1 = right edge
    emma.look(x * 2 - 1, 1);
  }
  input.addEventListener("input", () => {
    fitInput();
    sound.fx("type");
    if (request) return;
    emma.set("listening", 1800);
    emma.nod();
    watchCaret();
  });
  input.addEventListener("focus", () => { if (!request) { emma.set("listening", 1500); watchCaret(); } });

  submit.addEventListener("pointerenter", () => { if (!request) { emma.set("ready"); emma.look(1, 1); } });
  submit.addEventListener("pointerleave", () => { if (!request) emma.set("idle"); });
  for (const button of document.querySelectorAll("[data-ask]")) {
    button.addEventListener("pointerenter", (event) => {
      if (event.pointerType === "mouse") sound.fx("hover");
      if (!request) emma.set("listening", 1400);
    });
  }

  /* ---------- Emma ---------- */
  function makeEmma() {
    const button = $("emma"), bubble = $("bubble"), full = $("full-emma"), body = document.body;
    const nodder = $("emma-hero").querySelector(".emma-nod");
    const quips = ["Hi, I'm Emma. Ask me anything.", "Midship cabins sway the least.", "Aft is the back. Forward is the front.", "Pack a swimsuit in your carry-on.", "Port is left. Both have four letters."];
    let state = "idle", backToIdle, hideBubble, closeMouth, quip = 0;
    const REST = 0, SMILE = 0.42;
    let mouth = REST, mouthGoal = REST, mouthFrame = 0;
    const livePlaces = () => document.querySelectorAll(".stage, .qa.live");
    function moveMouth(goal) {
      mouthGoal = goal;
      if (reducedMotion.matches) { mouth = goal; livePlaces().forEach((p) => shapeMouth(p, mouth)); return; }
      if (!mouthFrame) mouthFrame = requestAnimationFrame(mouthStep);
    }
    function mouthStep() {
      mouth += (mouthGoal - mouth) * 0.32;
      if (Math.abs(mouthGoal - mouth) < 0.01) mouth = mouthGoal;
      livePlaces().forEach((p) => shapeMouth(p, mouth));
      mouthFrame = mouth === mouthGoal ? 0 : requestAnimationFrame(mouthStep);
    }
    shapeMouth(document, REST);

    // The full figure reuses the same drawing.
    full.append(portrait($("emma-figure"), "0 0 360 860"));
    full.addEventListener("pointerenter", () => { full.dataset.emma = "delight"; shapeMouth(full, SMILE); sound.fx("delight"); });
    full.addEventListener("pointerleave", () => { full.dataset.emma = "idle"; shapeMouth(full, REST); });

    function portrait(source, viewBox, offset = "0 0") {
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", viewBox);
      svg.setAttribute("aria-hidden", "true");
      const copy = source.cloneNode(true);
      copy.removeAttribute("id");
      if (offset !== "0 0") copy.setAttribute("transform", `translate(${offset})`);
      svg.append(copy);
      return svg;
    }

    const api = {
      /** Change pose. With `ms`, drift back to idle afterwards. */
      set(next, ms) {
        clearTimeout(backToIdle);
        if (next !== state) sound.pose(next);
        state = next;
        // She is in two places at once: above the question box and beside the live answer.
        for (const place of livePlaces()) place.dataset.emma = state;
        moveMouth(state === "delight" ? SMILE : state === "talking" && reducedMotion.matches ? 0.35 : REST);
        if (state === "idle") api.look(0, 0);
        if (ms) backToIdle = setTimeout(() => api.set("idle"), ms);
      },
      /** x and y from -1 to 1. */
      look(x, y) {
        body.style.setProperty("--look-x", `${(x * 6).toFixed(1)}px`);
        body.style.setProperty("--look-y", `${(y * 5).toFixed(1)}px`);
      },
      /** One mouth movement per streamed chunk, closing if the stream pauses. */
      speak() {
        if (reducedMotion.matches) return;
        moveMouth(0.1 + Math.random() * 0.45);
        clearTimeout(closeMouth);
        closeMouth = setTimeout(() => { if (state === "talking") moveMouth(REST); }, 180);
      },
      nod() {
        if (reducedMotion.matches) return;
        nodder.animate([{ transform: "none" }, { transform: "translateY(1.5px) rotate(.6deg)" }, { transform: "none" }], { duration: 170, easing: "ease-out" });
      },
      say(text, ms) {
        clearTimeout(hideBubble);
        if (text) { bubble.textContent = text; sound.fx("bubble"); }
        bubble.classList.toggle("on", Boolean(text));
        if (text && ms) hideBubble = setTimeout(() => bubble.classList.remove("on"), ms);
      },
      face() {
        const svg = portrait($("emma-face"), "0 0 560 560", "280 310");
        svg.setAttribute("class", "face");
        return svg;
      },
    };

    const greet = () => {
      if (request) return;
      api.set("delight", 2600);
      api.say(quips[quip++ % quips.length], 2600);
    };
    button.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") greet(); });
    button.addEventListener("click", greet);

    // When idle, her eyes follow the mouse.
    document.addEventListener("pointermove", (event) => {
      if (event.pointerType !== "mouse" || state !== "idle" || reducedMotion.matches) return;
      const box = button.getBoundingClientRect();
      const clamp = (n) => Math.max(-1, Math.min(1, n));
      api.look(clamp((event.clientX - box.left - box.width / 2) / 400), clamp((event.clientY - box.top - box.height * 0.33) / 300));
    }, { passive: true });

    return api;
  }
});
