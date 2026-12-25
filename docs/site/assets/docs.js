// Silicon docs: builds the Accounts-style sidebar and panel around each page's <main class="doc">,
// and turns code blocks and tables into list cards. Pages stay plain HTML and read fine without it.

const ICONS = {
  home: '<path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  play: '<circle cx="12" cy="12" r="10"/><path d="m10 8 6 4-6 4z"/>',
  sliders: '<path d="M21 4h-7M10 4H3M21 12h-9M8 12H3M21 20h-5M12 20H3M14 2v4M8 10v4M16 18v4"/>',
  sparkles: '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/><path d="M20 3v4M22 5h-4M4 17v2M5 18H3"/>',
  chat: '<path d="M14 9a2 2 0 0 1-2 2H6l-4 4V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2z"/><path d="M18 9h2a2 2 0 0 1 2 2v11l-4-4h-6a2 2 0 0 1-2-2v-1"/>',
  zap: '<path d="M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z"/>',
  code: '<path d="m16 18 6-6-6-6M8 6l-6 6 6 6"/>',
  package: '<path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5M12 22V12"/>',
  grid: '<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',
  book: '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  terminal: '<path d="m4 17 6-6-6-6M12 19h8"/>',
  file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4M16 13H8M16 17H8M10 9H8"/>',
  folder: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
};
const icon = (name) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

const NAV = [
  [
    { href: "index.html", title: "Overview", icon: "home", k: "silicon docs introduction words carbon isi session ting app dna omni" },
    { href: "install.html", title: "Install and run", icon: "folder", k: "install init connect run check models commands update auto-update omni python setup" },
    { href: "quickstart.html", title: "Your first silicon", icon: "play", k: "quickstart tutorial helper run first" },
  ],
  [
    { href: "settings.html", title: "Settings and apps", icon: "sliders", k: "id token home apps app secrets people per person" },
    { href: "isis.html", title: "Isis and models", icon: "sparkles", k: "isi model dna skills heartbeat new_session talks_to omni temperature" },
    { href: "sessions.html", title: "Sessions", icon: "chat", k: "session stop restart fork history on_busy run" },
    { href: "events.html", title: "Events", icon: "zap", k: "on ting reply schedule every failed stop model_change tings handler" },
    { href: "code.html", title: "Code", icon: "code", k: "if for def state python functions built-ins errors send" },
    { href: "registry.html", title: "Imports and the registry", icon: "package", k: "import publish ids gene function starter parameters apps" },
  ],
  [
    { href: "examples.html", title: "Examples", icon: "grid", k: "helper coach tutor jev pager complete" },
    { href: "reference.html", title: "Reference", icon: "book", k: "cheat sheet keywords fields built-ins durations" },
  ],
];
const UPDATED = "Updated November 28, 2026";
const SPEC = "interpreter-guide.md";

const page = location.pathname.split("/").pop() || "index.html";
const pages = NAV.flat();
const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const el = (tag, attrs = {}, html = "") => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.innerHTML = html;
  return node;
};

// ---- syntax colors -----------------------------------------------------------------------------

const KEYWORDS = new Set(("isi models on def from import if elif else for in return and or not pass del continue " +
  "break app True False None try except class with as lambda").split(" "));
const TOKENS = /(#[^\n]*)|([fF]?"""[\s\S]*?"""|[fF]?"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(![ \t][^\n#\],]*)|(\b\d+(?:\.\d+)?(?:messages|min|sec|[mhdks])?\b)|([A-Za-z_]\w*)/g;

function highlightCode(src) {
  let out = "", last = 0;
  for (const m of src.matchAll(TOKENS)) {
    out += esc(src.slice(last, m.index));
    const [text, com, str, sh, num, word] = m;
    if (com) out += `<span class="tok-com">${esc(text)}</span>`;
    else if (str) out += `<span class="tok-str">${esc(text)}</span>`;
    else if (sh) out += `<span class="tok-sh">${esc(text)}</span>`;
    else if (num) out += `<span class="tok-num">${esc(text)}</span>`;
    else if (word && KEYWORDS.has(word) && src[m.index + text.length] !== ".") out += `<span class="tok-key">${esc(text)}</span>`;
    else out += esc(text);
    last = m.index + text.length;
  }
  return out + esc(src.slice(last));
}

function highlightShell(src) {
  return src.split("\n").map((line) => {
    if (line.trim().startsWith("#")) return `<span class="tok-com">${esc(line)}</span>`;
    const hash = line.indexOf(" #");
    const body = hash >= 0 ? line.slice(0, hash) : line;
    const comment = hash >= 0 ? `<span class="tok-com">${esc(line.slice(hash))}</span>` : "";
    return esc(body).replace(/^(\s*)(\S+)/, '$1<span class="tok-key">$2</span>') + comment;
  }).join("\n");
}

const LANGS = {
  silicon: ["Silicon", "sparkles"], python: ["Python", "code"], shell: ["Shell", "terminal"],
  files: ["Files", "folder"], markdown: ["Markdown", "file"],
};

function buildCode(pre) {
  const lang = pre.dataset.lang || "silicon";
  const src = pre.textContent.replace(/^\n/, "").replace(/\s+$/, "");
  const code = pre.querySelector("code") || pre;
  if (lang === "silicon" || lang === "python") code.innerHTML = highlightCode(src);
  else if (lang === "shell") code.innerHTML = highlightShell(src);
  else code.textContent = src;

  const [label, iconName] = LANGS[lang] || [lang, "file"];
  const box = el("figure", { class: "code" });
  const head = el("div", { class: "code-head" },
    `<span class="code-label"><span class="code-icon">${icon(iconName)}</span>${label}</span>`);
  const copy = el("button", { class: "copy", type: "button" }, "Copy");
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(src); }
    catch { const range = document.createRange(); range.selectNodeContents(code); getSelection().removeAllRanges(); getSelection().addRange(range); document.execCommand("copy"); getSelection().removeAllRanges(); }
    copy.textContent = "Copied";
    setTimeout(() => { copy.textContent = "Copy"; }, 1400);
  });
  head.append(copy);
  pre.replaceWith(box);
  box.append(head, pre);
}

// ---- sidebar -----------------------------------------------------------------------------------

function buildSidebar() {
  const groups = NAV.map((group) => `<div class="nav-group">${group.map((item) =>
    `<a href="${item.href}" data-k="${esc((item.title + " " + item.k).toLowerCase())}"${item.href === page ? ' aria-current="page"' : ""}>${icon(item.icon)}<span>${item.title}</span></a>`
  ).join("")}</div>`).join("");
  return el("aside", { class: "sidebar" }, `
    <a class="brand" href="index.html" aria-label="Team of Silicons Docs">
      <svg viewBox="0 0 24 11" aria-hidden="true"><rect width="11" height="11" rx="2"></rect><circle cx="18.5" cy="5.5" r="5.5"></circle></svg>
      <span>Team of Silicons <b>Docs</b></span>
    </a>
    <label class="search">${icon("search")}
      <input type="search" placeholder="Search" aria-label="Search the docs"><kbd>⌘K</kbd>
    </label>
    <nav class="nav" aria-label="Docs">${groups}<p class="nav-empty" hidden>Nothing matches.</p></nav>
    <div class="sidebar-foot">
      <a class="chip-button" href="${SPEC}">Full spec</a>
      <a class="chip-button" href="https://accounts.teamofsilicons.com/">Accounts</a>
    </div>`);
}

function wireSearch(side) {
  const input = side.querySelector(".search input");
  const links = [...side.querySelectorAll(".nav a")];
  const filter = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const link of links) {
      link.hidden = !words.every((w) => link.dataset.k.includes(w));
      shown += !link.hidden;
    }
    for (const group of side.querySelectorAll(".nav-group")) group.hidden = ![...group.querySelectorAll("a")].some((a) => !a.hidden);
    side.querySelector(".nav-empty").hidden = shown > 0;
  };
  input.addEventListener("input", filter);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { const first = links.find((a) => !a.hidden); if (first) location.href = first.href; }
    if (e.key === "Escape") { input.value = ""; filter(); input.blur(); }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault(); document.body.classList.add("menu-open"); input.focus(); input.select();
    }
  });
}

// ---- panel -------------------------------------------------------------------------------------

function slug(text) {
  return text.toLowerCase().replace(/[`"']/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

function buildPager(main) {
  const i = pages.findIndex((p) => p.href === page);
  if (i < 0) return;
  const prev = pages[i - 1], next = pages[i + 1];
  const pager = el("nav", { class: "pager", "aria-label": "Previous and next" });
  if (prev) pager.append(el("a", { href: prev.href, class: "prev" }, `<span>Previous</span><b>${prev.title}</b>`));
  if (next) pager.append(el("a", { href: next.href, class: "next" }, `<span>Next</span><b>${next.title}</b>`));
  main.append(pager);
}

function build() {
  const main = document.querySelector("main.doc");
  if (!main) return;

  const side = buildSidebar();
  wireSearch(side);

  const head = el("header", { class: "panel-head" },
    `<button class="menu-button" type="button" aria-label="Show the menu">${icon("menu")}</button>`);
  head.querySelector(".menu-button").addEventListener("click", (e) => { e.stopPropagation(); document.body.classList.toggle("menu-open"); });
  const h1 = main.querySelector("h1");
  if (h1) head.append(h1);

  const lead = main.querySelector(".lead");
  if (lead) lead.after(el("div", { class: "meta" }, `<span class="count">Draft</span><span>${UPDATED}</span>`));
  main.querySelectorAll("h2, h3").forEach((h) => { if (!h.id) h.id = slug(h.textContent); });
  main.querySelectorAll("pre").forEach(buildCode);
  main.querySelectorAll("table").forEach((t) => { const wrap = el("div", { class: "table" }); t.replaceWith(wrap); wrap.append(t); });
  buildPager(main);

  const panel = el("div", { class: "panel" });
  main.replaceWith(panel);
  panel.append(head, main);
  document.body.prepend(side);
  panel.addEventListener("click", () => document.body.classList.remove("menu-open"));
}

build();
