"use strict";

/* ==========================================================================
   PAGE LANGUAGE: American English (the default) or Russian.
   Loaded before app.js. Every text the page shows comes from PACKS through t(),
   and index.html marks its texts with:
     data-i18n="key"                 the element's text
     data-i18n-attr="attr:key;..."   attributes (placeholder, aria-label...)
     data-i18n-ask="key"             the question an example button asks
   index.html keeps the English text, for search engines and for visitors
   without JavaScript; i18n.test.mjs checks it matches PACKS.en.
   Emma answers in the language of the question, so the Russian page's
   example questions are in Russian.
   ========================================================================== */

/** The one list of languages. `switchTo` is what the button shows to switch to it,
    `short` what it shows on a phone. */
const LANGS = {
  en: { html: "en-US", switchTo: "English", short: "EN" },
  ru: { html: "ru", switchTo: "Русский", short: "RU" },
};
const DEFAULT_LANG = "en";

const PACKS = {
  en: {
    "page.title": "CruiseMate AI: Cruise lines, ships, categories, decks and cabins, explained in plain words.",
    "skip": "Skip to the question box",
    "brand.label": "CruiseMate AI, home",
    "tagline": "Ask about cruise ships and cabins.",
    "lang.label": "Switch the page to Russian",
    "sound": "Sound",
    "sound.label": "Sound effects",
    "theme.toDark": "Switch to dark mode",
    "theme.toLight": "Switch to light mode",
    "hero.title": "Got a cruise question? Ask\u00a0Emma.",
    "hero.lead": "Cruise lines, ships, categories, decks and cabins, explained in plain words.",
    "emma.label": "Say hello to Emma, your guest services host",
    "ask.label": "Your cruise question",
    "ask.placeholder": "Type your question",
    "ask.submit": "Submit",
    "ask.stop": "Stop",
    "ask.hint": "Press Enter to submit, Shift + Enter for a new line.",
    "chips.label": "Example questions",
    "chip.drinks": "Drink packages",
    "chip.drinks.ask": "What drink packages can I buy, and what do they include?",
    "chip.dining": "Dining on board",
    "chip.dining.ask": "What dining options are on board, and do I need to book?",
    "chip.excursions": "Shore excursions",
    "chip.excursions.ask": "How do I book shore excursions, and can I cancel them?",
    "chip.cancel": "Cancelling a cruise",
    "chip.cancel.ask": "What happens if I need to cancel my cruise?",
    "chip.cabins": "Cabin types",
    "chip.cabins.ask": "What types of cabins and suites are there?",
    "answers.title": "Your answers",
    "answers.new": "New chat",
    "basics.figure": "Emma, the CruiseMate guest services host, in a teal uniform blazer and coral scarf, holding a tablet",
    "basics.title": "Cruise basics",
    "basics.line.q": "How do I choose a cruise line?",
    "basics.line.a": "Start with who is travelling. Big mainstream lines suit families and first-timers, premium lines are calmer, and luxury lines include more in the fare.",
    "basics.line.button": "Ask Emma about cruise lines",
    "basics.line.ask": "Which cruise line should I choose?",
    "basics.size.q": "Does the size of the ship matter?",
    "basics.size.a": "Yes. Large ships have more restaurants, shows and pools. Small ships feel quieter and can dock in ports that large ships cannot reach.",
    "basics.size.button": "Ask Emma about ships",
    "basics.size.ask": "How big are the largest cruise ships?",
    "basics.category.q": "What are the main cabin categories?",
    "basics.category.a": "Most ships sell four: inside, oceanview, balcony and suite. Price rises in that order, mainly for daylight, outdoor space and extra service.",
    "basics.category.button": "Ask Emma about categories",
    "basics.category.ask": "What is the difference between cabin categories?",
    "basics.deck.q": "Which deck should I stay on?",
    "basics.deck.a": "Lower decks move less in rough water. Higher decks are closer to the pool and buffet. Check what sits directly above and below before you book.",
    "basics.deck.button": "Ask Emma about decks",
    "basics.deck.ask": "Which deck should I stay on?",
    "basics.cabin.q": "How do I pick a good cabin?",
    "basics.cabin.a": "Look for a cabin near the middle of the ship with other cabins above and below it. That position is usually the steadiest and the quietest.",
    "basics.cabin.button": "Ask Emma about cabins",
    "basics.cabin.ask": "Where on the ship is the quietest cabin location?",
    "footer": "Portfolio project by Harout, synthetic data. Always confirm details with the cruise line before you book.",

    "refused.422": "Please shorten your question.",
    "refused.429": "Too many questions. Try again in a minute.",
    "refused.503": "Busy right now. Try again shortly.",
    "chat.full": "That was {n} questions, so this one starts a new chat.",
    "chat.looking": "Let me look that up…",
    "chat.lookingStatus": "Emma is looking for an answer.",
    "chat.checking": "Checking the guides…",
    "chat.failed": "Sorry, I could not finish that answer.",
    "chat.stopped": "Stopped.",
    "chat.stoppedNote": "You stopped this answer.",
    "chat.says": "Emma says: {text}",
    "chat.sorry": "Sorry about that.",
    "chat.retry": "Try again",
    "chat.empty": "Type a question first.",
    "chat.newStarted": "Started a new chat.",
    "links.more": "More: ",
    "links.ship": "{name} page",
    "links.line": "{name} website",
    "feedback.ask": "Was this helpful?",
    "feedback.up": "Yes, helpful",
    "feedback.down": "No, not helpful",
    "feedback.thanksUp": "Thanks, glad it helped.",
    "feedback.thanksDown": "Thanks, I'll use that to improve.",
    "feedback.failed": "That did not go through. Please try again.",
    "emma.quips": [
      "Hi, I'm Emma. Ask me anything.",
      "Ask me in English or Russian.",
      "Midship cabins sway the least.",
      "Aft is the back. Forward is the front.",
      "Pack a swimsuit in your carry-on.",
      "Port is left. Both have four letters.",
    ],
  },

  ru: {
    "page.title": "CruiseMate AI: круизные компании, лайнеры, категории, палубы и каюты простыми словами.",
    "skip": "Перейти к полю вопроса",
    "brand.label": "CruiseMate AI, главная",
    "tagline": "Спросите о круизных лайнерах и каютах.",
    "lang.label": "Переключить страницу на английский",
    "sound": "Звук",
    "sound.label": "Звуковые эффекты",
    "theme.toDark": "Включить тёмную тему",
    "theme.toLight": "Включить светлую тему",
    "hero.title": "Есть вопрос о круизе? Спросите\u00a0Эмму.",
    "hero.lead": "Круизные компании, лайнеры, категории, палубы и каюты простыми словами.",
    "emma.label": "Поздоровайтесь с Эммой, вашим администратором",
    "ask.label": "Ваш вопрос о круизе",
    "ask.placeholder": "Напишите вопрос",
    "ask.submit": "Отправить",
    "ask.stop": "Стоп",
    "ask.hint": "Enter — отправить, Shift + Enter — новая строка.",
    "chips.label": "Примеры вопросов",
    "chip.drinks": "Пакеты напитков",
    "chip.drinks.ask": "Какие пакеты напитков можно купить и что в них входит?",
    "chip.dining": "Питание на борту",
    "chip.dining.ask": "Какие рестораны есть на борту и нужно ли их бронировать?",
    "chip.excursions": "Береговые экскурсии",
    "chip.excursions.ask": "Как забронировать береговые экскурсии и можно ли их отменить?",
    "chip.cancel": "Отмена круиза",
    "chip.cancel.ask": "Что будет, если мне нужно отменить круиз?",
    "chip.cabins": "Типы кают",
    "chip.cabins.ask": "Какие бывают каюты и люксы?",
    "answers.title": "Ваши ответы",
    "answers.new": "Новый чат",
    "basics.figure": "Эмма, администратор CruiseMate, в бирюзовом форменном жакете и коралловом шарфе, с планшетом в руках",
    "basics.title": "Основы круиза",
    "basics.line.q": "Как выбрать круизную компанию?",
    "basics.line.a": "Начните с того, кто едет. Крупные массовые компании подходят семьям и новичкам, премиальные спокойнее, а в цену у люксовых входит больше.",
    "basics.line.button": "Спросить Эмму о круизных компаниях",
    "basics.line.ask": "Какую круизную компанию мне выбрать?",
    "basics.size.q": "Важен ли размер лайнера?",
    "basics.size.a": "Да. На больших лайнерах больше ресторанов, шоу и бассейнов. На маленьких тише, и они заходят в порты, куда большие не могут.",
    "basics.size.button": "Спросить Эмму о лайнерах",
    "basics.size.ask": "Насколько велики самые большие круизные лайнеры?",
    "basics.category.q": "Какие основные категории кают?",
    "basics.category.a": "На большинстве лайнеров их четыре: внутренняя, с окном, с балконом и люкс. Цена растёт в этом порядке, в основном за дневной свет, своё место на воздухе и дополнительный сервис.",
    "basics.category.button": "Спросить Эмму о категориях",
    "basics.category.ask": "Чем отличаются категории кают?",
    "basics.deck.q": "На какой палубе лучше жить?",
    "basics.deck.a": "На нижних палубах меньше качает в шторм. Верхние ближе к бассейну и шведскому столу. Перед бронированием проверьте, что находится прямо над каютой и под ней.",
    "basics.deck.button": "Спросить Эмму о палубах",
    "basics.deck.ask": "На какой палубе лучше жить?",
    "basics.cabin.q": "Как выбрать хорошую каюту?",
    "basics.cabin.a": "Ищите каюту ближе к середине лайнера, с другими каютами сверху и снизу. Там обычно меньше всего качает и тише всего.",
    "basics.cabin.button": "Спросить Эмму о каютах",
    "basics.cabin.ask": "Где на лайнере самые тихие каюты?",
    "footer": "Портфолио-проект Harout, данные условные. Перед бронированием всегда уточняйте детали у круизной компании.",

    "refused.422": "Пожалуйста, сократите вопрос.",
    "refused.429": "Слишком много вопросов. Попробуйте через минуту.",
    "refused.503": "Сейчас много запросов. Попробуйте чуть позже.",
    "chat.full": "Достигнут предел в {n} вопросов, поэтому этот вопрос начинает новый чат.",
    "chat.looking": "Сейчас посмотрю…",
    "chat.lookingStatus": "Эмма ищет ответ.",
    "chat.checking": "Смотрю в справочниках…",
    "chat.failed": "Извините, не получилось закончить ответ.",
    "chat.stopped": "Остановлено.",
    "chat.stoppedNote": "Вы остановили этот ответ.",
    "chat.says": "Эмма отвечает: {text}",
    "chat.sorry": "Извините.",
    "chat.retry": "Попробовать ещё раз",
    "chat.empty": "Сначала напишите вопрос.",
    "chat.newStarted": "Начат новый чат.",
    "links.more": "Подробнее: ",
    "links.ship": "страница {name}",
    "links.line": "сайт {name}",
    "feedback.ask": "Ответ помог?",
    "feedback.up": "Да, помог",
    "feedback.down": "Нет, не помог",
    "feedback.thanksUp": "Спасибо, рада, что помогла.",
    "feedback.thanksDown": "Спасибо, учту, чтобы отвечать лучше.",
    "feedback.failed": "Не получилось отправить. Попробуйте ещё раз.",
    "emma.quips": [
      "Привет, я Эмма. Спрашивайте о чём угодно.",
      "Я отвечаю по-русски и по-английски.",
      "В каютах посередине лайнера качает меньше всего.",
      "Корма — это зад судна, нос — перёд.",
      "Положите купальник в ручную кладь.",
      "Левый борт по-морскому — бакборт, правый — штирборт.",
    ],
  },
};

const i18n = (() => {
  const saved = {
    get() { try { return localStorage.getItem("lang"); } catch { return null; } },
    set(value) { try { localStorage.setItem("lang", value); } catch { /* private mode */ } },
  };
  let lang = LANGS[saved.get()] ? saved.get() : DEFAULT_LANG;

  /** The text for `key` in the page's language, with {name} filled from `vars`.
      A missing Russian text falls back to English and is reported. */
  function t(key, vars = {}) {
    let value = PACKS[lang][key];
    if (value === undefined) {
      console.warn(`i18n: no "${key}" in ${lang}`);
      value = PACKS[DEFAULT_LANG][key] ?? `⟦${key}⟧`;
    }
    return typeof value === "string" ? value.replace(/\{(\w+)\}/g, (_, name) => vars[name] ?? "") : value;
  }

  /** Puts the page's language on everything index.html marks. */
  function apply(scope = document) {
    document.documentElement.lang = LANGS[lang].html;
    document.title = t("page.title");
    for (const node of scope.querySelectorAll("[data-i18n]")) node.textContent = t(node.dataset.i18n);
    for (const node of scope.querySelectorAll("[data-i18n-ask]")) node.dataset.ask = t(node.dataset.i18nAsk);
    for (const node of scope.querySelectorAll("[data-i18n-attr]")) {
      for (const pair of node.dataset.i18nAttr.split(";")) {
        const [attr, key] = pair.split(":");
        node.setAttribute(attr, t(key));
      }
    }
  }

  return {
    t, apply,
    get lang() { return lang; },
    /** The language the switch button offers: the other one. */
    get other() { return lang === "en" ? "ru" : "en"; },
    set(next) { if (LANGS[next]) { lang = next; saved.set(next); } },
  };
})();
const t = i18n.t;
