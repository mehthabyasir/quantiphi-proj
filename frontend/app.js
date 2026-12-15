"use strict";

/* ---------------------------------------------------------------- identity & api */
const USER_KEY = "brief-user-id";
const USER_ID = localStorage.getItem(USER_KEY) || crypto.randomUUID();
localStorage.setItem(USER_KEY, USER_ID);

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: { "X-User-Id": USER_ID, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`;
    throw new Error(detail);
  }
  return data;
}

/* ---------------------------------------------------------------- state */
const PAGE_SIZE = 12;
const $ = (id) => document.getElementById(id);
const els = {
  tabs: $("tabs"), grid: $("grid"), status: $("status"), sentinel: $("sentinel"), banner: $("banner"),
  viewHeader: $("view-header"), viewTitle: $("view-title"), viewSubtitle: $("view-subtitle"), viewAction: $("view-action"),
  search: $("search-input"), reader: $("reader"), toast: $("toast"),
};

const state = {
  config: null,
  view: { type: "category", key: "tech" },
  page: 1, hasMore: true, loading: false, gen: 0,
  articles: new Map(),           // id -> article currently rendered
  library: { history: new Set(), bookmarks: new Set() },
  current: null,                 // article open in reading mode
};

/* ---------------------------------------------------------------- formatting */
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
function timeAgo(iso) {
  const secs = (new Date(iso) - Date.now()) / 1000;
  const units = [["year", 31536000], ["month", 2592000], ["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [unit, s] of units) if (Math.abs(secs) >= s) return rtf.format(Math.round(secs / s), unit);
  return "just now";
}
const fullDate = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const categoryLabel = (key) => state.config?.categories.find((c) => c.key === key)?.label ?? key;

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null && c !== false) node.append(c);
  return node;
}

function toast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.add("show");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => els.toast.classList.remove("show"), 2200);
}

/* ---------------------------------------------------------------- cards */
function thumb(article, cls = "thumb") {
  const box = el("div", { class: cls });
  const fallback = () => {
    box.replaceChildren(article.source.trim()[0]?.toUpperCase() ?? "•");
    box.classList.add("placeholder");
  };
  if (!article.imageUrl) { fallback(); return box; }
  const img = el("img", { src: article.imageUrl, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
  img.addEventListener("error", fallback, { once: true });
  box.append(img);
  return box;
}

// Summaries live outside the article objects so they survive card re-renders and view switches.
const summaries = new Map(); // id -> { status: "loading" | "done", data, open }

function summaryBlock(article) {
  const s = summaries.get(article.id);
  if (s?.status === "loading") {
    return el("div", { class: "summary loading", "aria-live": "polite" },
      el("div", { class: "summary-head" }, "✦ Summarizing…"),
      el("div", { class: "line" }), el("div", { class: "line", style: "width:85%" }), el("div", { class: "line", style: "width:70%" }));
  }
  if (s?.status === "done" && s.open) {
    return el("div", { class: "summary", "aria-label": "Summary" },
      el("div", { class: "summary-head" }, "✦ Summary"),
      el("ul", {}, s.data.bullets.map((b) => el("li", {}, b))),
      s.data.basis === "excerpt" ? el("p", { class: "summary-note" }, "Based on the excerpt the provider shared.") : null);
  }
  return article.description ? el("p", { class: "desc" }, article.description) : null;
}

function card(article) {
  const isLibrary = state.view.type === "bookmarks" || state.view.type === "history";
  const s = summaries.get(article.id);
  const expanded = s?.status === "loading" || (s?.status === "done" && s.open);
  const node = el("article", {
    class: `card${expanded ? " expanded" : ""}`, tabindex: "0", role: "button", "aria-label": article.title, dataset: { id: article.id },
    onclick: () => openReader(article.id),
    onkeydown: (e) => {
      if (e.target !== e.currentTarget) return; // let inner buttons handle their own keys
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openReader(article.id); }
    },
  },
    thumb(article),
    el("div", { class: "card-body" },
      el("div", { class: "meta" },
        el("span", { class: "tag" }, article.source),
        state.view.type !== "category" && article.category !== "search" ? el("span", {}, categoryLabel(article.category)) : null,
        el("time", { datetime: article.publishedAt, title: fullDate(article.publishedAt) }, timeAgo(article.publishedAt)),
      ),
      el("h3", {}, article.title),
      summaryBlock(article),
      article.reason ? el("span", { class: "reason" }, article.reason) : null,
      isLibrary && article.savedAt
        ? el("span", { class: "reason" }, `${state.view.type === "history" ? "Read" : "Saved"} ${timeAgo(article.savedAt)}`)
        : null,
      el("div", { class: "card-actions" },
        el("button", {
          class: "summarize", type: "button", disabled: s?.status === "loading",
          "aria-expanded": String(Boolean(s?.open && s.status === "done")),
          onclick: (e) => { e.stopPropagation(); toggleSummary(article.id); },
        }, s?.status === "loading" ? "Summarizing…" : s?.status === "done" && s.open ? "Show description" : "✦ Summarize"),
      ),
    ),
  );
  if (isLibrary) {
    node.append(el("button", {
      class: "remove", "aria-label": `Remove ${article.title}`,
      onclick: (e) => { e.stopPropagation(); removeFromLibrary(state.view.type, article.id, node); },
    }, "Remove"));
  } else if (state.library.bookmarks.has(article.id)) {
    node.append(el("span", { class: "saved-mark", "aria-label": "Bookmarked" }, "★ Saved"));
  }
  return node;
}

function rerenderCard(id) {
  const node = els.grid.querySelector(`[data-id="${CSS.escape(id)}"]`);
  const article = state.articles.get(id);
  if (!node || !article) return;
  const hadFocus = node.contains(document.activeElement);
  const fresh = card(article);
  node.replaceWith(fresh);
  if (hadFocus) fresh.querySelector(".summarize")?.focus();
}

async function toggleSummary(id) {
  const s = summaries.get(id);
  if (s?.status === "loading") return;
  if (s?.status === "done") { // already fetched: just flip between summary and description
    s.open = !s.open;
    rerenderCard(id);
    return;
  }
  const article = state.articles.get(id);
  if (!article) return;
  summaries.set(id, { status: "loading" });
  rerenderCard(id);
  try {
    const { reason, savedAt, ...body } = article;
    const data = await api("/api/summarize", { method: "POST", body });
    summaries.set(id, { status: "done", data, open: true });
  } catch (err) {
    summaries.delete(id);
    toast(`Couldn’t summarize: ${err.message}`);
  }
  rerenderCard(id);
}

function skeletons(n = 6) {
  return Array.from({ length: n }, () =>
    el("div", { class: "card skeleton", "aria-hidden": "true" },
      el("div", { class: "thumb" }),
      el("div", { class: "card-body" }, el("div", { class: "line" }), el("div", { class: "line", style: "width:70%" }))));
}

/* ---------------------------------------------------------------- views */
const VIEW_META = {
  foryou: () => ["For You", "Ranked by what you read and bookmark"],
  bookmarks: () => ["Bookmarks", "Articles you saved for later"],
  history: () => ["Reading history", "Articles you added to history"],
  search: (v) => [`Results for “${v.q}”`, "Searching across all sources"],
};

function renderTabs() {
  const tabs = [
    { id: "foryou", label: "★ For You", view: { type: "foryou" } },
    ...state.config.categories.map((c) => ({ id: c.key, label: c.label, view: { type: "category", key: c.key } })),
    { sep: true },
    { id: "bookmarks", label: "Bookmarks", view: { type: "bookmarks" } },
    { id: "history", label: "History", view: { type: "history" } },
  ];
  els.tabs.replaceChildren(...tabs.map((t) => t.sep ? el("span", { class: "tab-sep" }) :
    el("button", {
      class: "tab", "aria-current": String(viewId(state.view) === t.id),
      onclick: () => setView(t.view),
    }, t.label)));
}

const viewId = (v) => (v.type === "category" ? v.key : v.type);

function setView(view, { push = true } = {}) {
  state.view = view;
  state.gen += 1;
  state.page = 1;
  state.hasMore = true;
  state.loading = false;
  state.articles.clear();
  els.grid.replaceChildren();
  els.status.textContent = "";
  if (view.type !== "search") els.search.value = "";
  if (push) {
    const hash = view.type === "search" ? `#search=${encodeURIComponent(view.q)}` : `#${viewId(view)}`;
    history.replaceState(null, "", hash);
  }

  const meta = VIEW_META[view.type]?.(view);
  els.viewHeader.hidden = !meta;
  if (meta) [els.viewTitle.textContent, els.viewSubtitle.textContent] = meta;
  els.viewAction.hidden = true;
  if (view.type === "history" || view.type === "bookmarks") {
    els.viewAction.hidden = false;
    els.viewAction.textContent = view.type === "history" ? "Clear history" : "Remove all";
    els.viewAction.onclick = () => clearLibrary(view.type);
  }

  renderTabs();
  window.scrollTo({ top: 0 });
  loadMore();
}

function endpointFor(view, page) {
  const q = `page=${page}&pageSize=${PAGE_SIZE}`;
  switch (view.type) {
    case "category": return `/api/articles?category=${view.key}&${q}`;
    case "foryou": return `/api/recommendations?${q}`;
    case "search": return `/api/search?q=${encodeURIComponent(view.q)}&${q}`;
    default: return `/api/${view.type}`; // bookmarks / history: one request, no paging
  }
}

async function loadMore() {
  if (state.loading || !state.hasMore) return;
  state.loading = true;
  const gen = state.gen;
  const placeholders = skeletons(state.page === 1 ? 9 : 3);
  els.grid.append(...placeholders);
  els.status.textContent = "";

  try {
    const data = await api(endpointFor(state.view, state.page));
    if (gen !== state.gen) return; // user switched views meanwhile
    const isLibrary = Array.isArray(data);
    const items = isLibrary ? data : data.articles;
    const fresh = items.filter((a) => !state.articles.has(a.id));
    fresh.forEach((a) => state.articles.set(a.id, a));
    placeholders.forEach((p) => p.remove());
    els.grid.append(...fresh.map(card));

    state.hasMore = !isLibrary && data.hasMore;
    state.page += 1;

    if (!isLibrary && state.view.type === "foryou" && state.page === 2 && !data.personalized) {
      els.viewSubtitle.textContent = "Read or bookmark a few articles and this feed will adapt to you. For now, here’s what’s new.";
    }
    if (state.articles.size === 0) {
      els.status.textContent = {
        bookmarks: "No bookmarks yet. Open an article and tap Bookmark.",
        history: "Your history is empty. Open an article and tap Add to History.",
        search: "No articles matched your search.",
      }[state.view.type] ?? "No articles available right now.";
    } else if (!state.hasMore && !isLibrary) {
      els.status.textContent = "You’re all caught up.";
    }
    if (!isLibrary && data.warnings?.length) console.warn("Provider warnings:", data.warnings);
  } catch (err) {
    if (gen !== state.gen) return;
    placeholders.forEach((p) => p.remove());
    els.status.replaceChildren(
      el("p", {}, err.message),
      el("button", { class: "btn", onclick: () => loadMore() }, "Try again"));
    state.loading = false;
    return;
  }
  state.loading = false;
  // If the first pages don't fill the screen, the sentinel stays visible and the observer won't refire.
  requestAnimationFrame(() => {
    if (state.hasMore && els.sentinel.getBoundingClientRect().top < window.innerHeight + 400) loadMore();
  });
}

new IntersectionObserver((entries) => {
  if (entries.some((e) => e.isIntersecting)) loadMore();
}, { rootMargin: "600px 0px" }).observe(els.sentinel);

/* ---------------------------------------------------------------- reading mode */
// Articles opened from "Related coverage" form a stack so the reader can go back.
const readerStack = [];

function openReader(ref, { push = false } = {}) {
  const a = typeof ref === "string" ? state.articles.get(ref) : ref;
  if (!a) return;
  if (push && state.current) readerStack.push(state.current);
  else if (!push) readerStack.length = 0;
  state.current = a;
  const back = $("reader-back");
  back.hidden = readerStack.length === 0;
  if (!back.hidden) back.textContent = `← Back to “${readerStack.at(-1).title.slice(0, 60)}${readerStack.at(-1).title.length > 60 ? "…" : ""}”`;
  $("reader-media").replaceChildren(...(a.imageUrl ? [thumb(a, "reader-thumb")] : []));
  $("reader-meta").replaceChildren(
    el("span", { class: "tag" }, a.source),
    a.category !== "search" ? el("span", {}, categoryLabel(a.category)) : null,
    el("time", { datetime: a.publishedAt }, fullDate(a.publishedAt)),
  );
  $("reader-title").textContent = a.title;
  $("reader-byline").textContent = a.author ? `By ${a.author}` : "";

  const paragraphs = [];
  if (a.description) paragraphs.push(el("p", { class: "lede" }, a.description));
  const body = (a.content || "").split(/\n{2,}/).map((t) => t.trim()).filter(Boolean);
  // Providers often repeat the description as the start of the content.
  for (const t of body) if (!a.description || !a.description.startsWith(t.slice(0, 60))) paragraphs.push(el("p", {}, t));
  $("reader-text").replaceChildren(...paragraphs);
  $("reader-truncated").hidden = !a.contentTruncated && body.length > 0;
  $("btn-original").href = a.url;
  updateReaderButtons();
  if (!els.reader.open) els.reader.showModal();
  els.reader.querySelector(".reader-body").scrollTop = 0;
  resetRelated(a);
}

/* ---------------------------------------------------------------- related coverage (inside the reader) */
const related = { article: null, page: 1, hasMore: true, loading: false, gen: 0, ids: new Set() };

function resetRelated(article) {
  Object.assign(related, { article, page: 1, hasMore: true, loading: false, gen: related.gen + 1, ids: new Set([article.id]) });
  // Don't suggest articles already in the back stack.
  readerStack.forEach((a) => related.ids.add(a.id));
  $("related-list").replaceChildren();
  $("related-status").textContent = "";
  loadRelated();
}

function relatedItem(a) {
  const open = () => openReader(a, { push: true });
  return el("button", { class: "related-item", type: "button", onclick: open },
    thumb(a, "related-thumb"),
    el("span", { class: "related-text" },
      el("span", { class: `related-reason${a.reason === "Same story" ? " same" : ""}` }, a.reason ?? ""),
      el("span", { class: "related-headline" }, a.title),
      el("span", { class: "related-meta" }, `${a.source} · ${timeAgo(a.publishedAt)}`)));
}

async function loadRelated() {
  if (related.loading || !related.hasMore || !related.article) return;
  related.loading = true;
  const gen = related.gen;
  $("related-status").textContent = "Finding related stories…";
  try {
    const { reason, savedAt, ...body } = related.article;
    const data = await api(`/api/related?page=${related.page}&pageSize=8`, { method: "POST", body });
    if (gen !== related.gen) return;
    const fresh = data.articles.filter((a) => !related.ids.has(a.id));
    fresh.forEach((a) => related.ids.add(a.id));
    $("related-list").append(...fresh.map(relatedItem));
    related.page += 1;
    related.hasMore = data.hasMore;
    $("related-status").textContent = related.ids.size <= 1 ? "Nothing related right now." : related.hasMore ? "" : "That’s everything for now.";
  } catch (err) {
    if (gen !== related.gen) return;
    $("related-status").replaceChildren(
      el("span", {}, `${err.message} `),
      el("button", { class: "btn ghost", onclick: () => loadRelated() }, "Try again"));
    related.loading = false;
    return;
  }
  related.loading = false;
  // Keep filling while the sentinel is still on screen (short articles).
  requestAnimationFrame(() => {
    const body = els.reader.querySelector(".reader-body");
    const s = $("related-sentinel").getBoundingClientRect(), b = body.getBoundingClientRect();
    if (related.hasMore && els.reader.open && s.top < b.bottom + 200) loadRelated();
  });
}

new IntersectionObserver((entries) => {
  if (entries.some((e) => e.isIntersecting)) loadRelated();
}, { root: document.querySelector(".reader-body"), rootMargin: "300px 0px" }).observe($("related-sentinel"));

$("reader-back").addEventListener("click", () => {
  const prev = readerStack.pop();
  if (!prev) return;
  const rest = [...readerStack];
  openReader(prev);          // resets the stack...
  readerStack.push(...rest); // ...so restore what's left behind it
  const back = $("reader-back");
  back.hidden = readerStack.length === 0;
  if (!back.hidden) back.textContent = `← Back to “${readerStack.at(-1).title.slice(0, 60)}${readerStack.at(-1).title.length > 60 ? "…" : ""}”`;
});

function updateReaderButtons() {
  const a = state.current;
  if (!a) return;
  const inHistory = state.library.history.has(a.id);
  const saved = state.library.bookmarks.has(a.id);
  const h = $("btn-history"), b = $("btn-bookmark");
  h.textContent = inHistory ? "✓ In History" : "Add to History";
  h.classList.toggle("active", inHistory);
  h.setAttribute("aria-pressed", inHistory);
  b.textContent = saved ? "★ Bookmarked" : "☆ Bookmark";
  b.classList.toggle("active", saved);
  b.classList.toggle("primary", !saved);
  b.setAttribute("aria-pressed", saved);
}

async function toggle(kind, btn) {
  const a = state.current;
  if (!a) return;
  const has = state.library[kind].has(a.id);
  btn.disabled = true;
  try {
    if (has) {
      await api(`/api/${kind}/${a.id}`, { method: "DELETE" });
      state.library[kind].delete(a.id);
      toast(kind === "bookmarks" ? "Bookmark removed" : "Removed from history");
    } else {
      const { reason, savedAt, ...article } = a;
      await api(`/api/${kind}`, { method: "POST", body: article });
      state.library[kind].add(a.id);
      toast(kind === "bookmarks" ? "Bookmarked" : "Added to history");
    }
    updateReaderButtons();
    refreshCardMark(a.id);
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
}

function refreshCardMark(id) {
  if (state.view.type === "bookmarks" || state.view.type === "history") return;
  const node = els.grid.querySelector(`[data-id="${CSS.escape(id)}"]`);
  if (node) node.replaceWith(card(state.articles.get(id)));
}

$("btn-history").addEventListener("click", (e) => toggle("history", e.currentTarget));
$("btn-bookmark").addEventListener("click", (e) => toggle("bookmarks", e.currentTarget));
$("reader-close").addEventListener("click", () => els.reader.close());
els.reader.addEventListener("click", (e) => { if (e.target === els.reader) els.reader.close(); });
els.reader.addEventListener("close", () => {
  // Library views reflect changes made in the reader once it closes.
  // The user may have browsed several related articles, so check every card, not just the last one.
  const v = state.view.type;
  if (v === "bookmarks" || v === "history") {
    for (const id of [...state.articles.keys()]) {
      if (!state.library[v].has(id)) {
        els.grid.querySelector(`[data-id="${CSS.escape(id)}"]`)?.remove();
        state.articles.delete(id);
      }
    }
    if (state.articles.size === 0) els.status.textContent = v === "history" ? "Your history is empty." : "No bookmarks yet.";
  }
  state.current = null;
  readerStack.length = 0;
  related.gen += 1; // drop any in-flight related request
});

/* ---------------------------------------------------------------- library actions */
async function removeFromLibrary(kind, id, node) {
  try {
    await api(`/api/${kind}/${id}`, { method: "DELETE" });
    state.library[kind].delete(id);
    state.articles.delete(id);
    node.remove();
    if (state.articles.size === 0) els.status.textContent = kind === "history" ? "Your history is empty." : "No bookmarks yet.";
  } catch (err) { toast(err.message); }
}

async function clearLibrary(kind) {
  if (!confirm(kind === "history" ? "Clear your entire reading history?" : "Remove all bookmarks?")) return;
  try {
    await api(`/api/${kind}`, { method: "DELETE" });
    state.library[kind].clear();
    setView({ type: kind });
  } catch (err) { toast(err.message); }
}

/* ---------------------------------------------------------------- search */
let searchTimer;
function runSearch(q) {
  q = q.trim();
  if (q.length >= 2) setView({ type: "search", q });
  else if (state.view.type === "search") setView({ type: "category", key: "tech" });
}
els.search.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => runSearch(els.search.value), 450);
});
$("search-form").addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(searchTimer); runSearch(els.search.value); });
$("brand").addEventListener("click", (e) => { e.preventDefault(); setView({ type: "category", key: "tech" }); });

/* ---------------------------------------------------------------- boot */
function viewFromHash() {
  const h = decodeURIComponent(location.hash.slice(1));
  if (h.startsWith("search=") && h.length > 8) return { type: "search", q: h.slice(7) };
  if (["foryou", "bookmarks", "history"].includes(h)) return { type: h };
  if (state.config.categories.some((c) => c.key === h)) return { type: "category", key: h };
  return { type: "category", key: state.config.categories[0].key };
}

(async function init() {
  try {
    state.config = await api("/api/config");
    const ids = await api("/api/library/ids");
    state.library.history = new Set(ids.history);
    state.library.bookmarks = new Set(ids.bookmarks);
  } catch (err) {
    els.status.textContent = `Could not reach the server: ${err.message}`;
    return;
  }
  const notes = [];
  if (state.config.demoMode) notes.push("Demo mode: showing sample articles. Add NEWSAPI_KEY or GNEWS_KEY to .env for live news.");
  if (state.config.storage !== "mongodb") notes.push("MongoDB is not connected, so bookmarks and history last until the server restarts.");
  if (notes.length) {
    els.banner.hidden = false;
    els.banner.replaceChildren(...notes.map((n) => el("div", {}, n)));
  }
  const v = viewFromHash();
  if (v.type === "search") els.search.value = v.q;
  setView(v, { push: false });
})();
