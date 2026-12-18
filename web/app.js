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
  document.querySelector(".p-ship").addEventListener("animationiteration", () => {
    if (!request) sound.fx("horn"); // another ship sails into view
  });

  const emma = makeEmma();
  let request = null; // AbortController while an answer is in progress
  let turns = conversation.load(); // [{ question, answer, answer_id, links?, choices?, rating? }] of this chat, oldest first

  /* Asking */
  async function ask(question) {
    if (turns.length >= CHAT_MAX_TURNS) newChat(t("chat.full", { n: CHAT_MAX_TURNS }));
    const controller = request = new AbortController();
    setBusy(true);
    $("answers").hidden = false;
    document.body.classList.add("has-chat");
    window.scrollTo({ top: 0, behavior: reducedMotion.matches ? "auto" : "smooth" });

    const entry = makeEntry(question);
    log.prepend(entry.node); // newest first, right under the question box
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
        emma.speak();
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
      turns.push({ question, answer, answer_id: final.answer_id, links: final.links, choices: final.choices });
      conversation.save(turns);
    }
    request = null;
    setBusy(false);
    if (failure) emma.set("sorry", 2600);
    else if (stopped) { sound.fx("stop"); emma.set("idle"); }
    else emma.set("delight", 1500);
    emma.say(failure ? t("chat.sorry") : "", 2600);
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
    for (const { question, answer, answer_id, links, choices, rating } of turns) {
      const entry = makeEntry(question);
      entry.finish(answer, { stopped: false, final: { answer_id, links, choices, rating }, problem: null });
      log.prepend(entry.node);
    }
  }

  function setBusy(busy) {
    form.classList.toggle("busy", busy);
    submit.querySelector("span").textContent = t(busy ? "ask.stop" : "ask.submit");
  }

  function makeEntry(question) {
    const face = emma.face();
    const body = el("div", { className: "md" });
    const waiting = el("div", { className: "waiting" });
    waiting.innerHTML = '<svg viewBox="0 0 60 20" aria-hidden="true"><path d="M-10 10q5-7 10 0t10 0 10 0 10 0 10 0 10 0 10 0 10 0"/></svg><span></span>';
    waiting.querySelector("span").textContent = t("chat.checking");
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
        if (stopped) body.append(el("p", { className: "note" }, t("chat.stoppedNote")));
        for (const { url, caption = "" } of final.images ?? []) {
          const src = safeUrl(url);
          if (src) body.append(el("figure", {}, el("img", { src: src.href, alt: caption }), el("figcaption", { className: "note" }, caption)));
        }
        if (final.links?.length) body.append(linkList(final.links));
        if (final.choices?.options?.length) body.append(choiceList(final.choices));
        if (final.answer_id) body.append(feedbackRow(final.answer_id, final.rating));
        if (problem) {
          const again = el("button", { type: "button", className: "retry" }, t("chat.retry"));
          again.addEventListener("click", () => { if (!request) retry(); });
          body.append(el("p", { className: "error-text" }, problem), again);
        }
      },
    };
  }

  /** "More: Icon of the Seas page ↗ · Royal Caribbean website ↗" */
  function linkList(links) {
    const list = el("ul");
    for (const { kind, name, url } of links) {
      const href = url && safeUrl(url);
      if (!href || !name) continue;
      const label = t(kind === "ship" ? "links.ship" : "links.line", { name });
      list.append(el("li", {}, el("a", { href: href.href, target: "_blank", rel: "noopener noreferrer" }, label, " ↗")));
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
  function feedbackRow(answerId, saved) {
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
          if (rating === "up" && !request) emma.set("delight", 1500);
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

  $("new-chat").addEventListener("click", () => {
    if (request) request.abort();
    sound.fx("tap");
    newChat(t("chat.newStarted"));
    input.focus();
  });
  /* Language: with two, a button offering the other one ("Русский"); with more, a menu. */
  const codes = Object.keys(i18n.languages);
  let switcher = $("lang");
  if (codes.length > 2) {
    const menu = el("select", { className: "lang", id: "lang" });
    for (const code of codes) menu.append(el("option", { value: code, lang: i18n.languages[code].html }, i18n.languages[code].name));
    switcher.replaceWith(menu);
    switcher = menu;
    switcher.addEventListener("change", () => switchTo(switcher.value));
  } else {
    switcher.addEventListener("click", () => switchTo(codes.find((code) => code !== i18n.lang)));
  }
  switcher.hidden = codes.length < 2;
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
      const quips = t("emma.quips");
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
