"use strict";

const $ = (id) => document.getElementById(id);
const csrf = document.cookie.split("; ").find((entry) => entry.startsWith("csrftoken="))?.slice(10);
const relayIds = ["base", "key", "model", "limit", "output-limit"];
let initialized = false;
let busy = false;
let liveState;
let latestUpdate = 0;

function text(id, value) {
  const element = $(id);
  if (element.textContent !== String(value)) element.textContent = value;
}

function updateIcons() {
  window.lucide?.createIcons();
}

function updateRegion(id, payload, render) {
  const el = $(id);
  const signature = JSON.stringify(payload);
  if (el.dataset.signature !== signature) {
    el.dataset.signature = signature;
    el.replaceChildren(...render());
  }
}

function element(tag, className, value) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (value !== undefined) el.textContent = value;
  return el;
}

function makeCard(card, position) {
  if (!card) {
    const slot = element("div", "slot");
    slot.setAttribute("aria-hidden", "true");
    const icon = document.createElement("i");
    icon.dataset.lucide = "plus";
    slot.append(icon);
    return slot;
  }

  const tile = element("article", "card");
  tile.title = [card.name, card.text].filter(Boolean).join("\n");
  const art = element("img", "card-image");
  art.alt = "";
  art.referrerPolicy = "no-referrer";
  art.addEventListener("error", () => art.classList.add("missing"), {once: true});
  if (card.id && /^[A-Za-z0-9_-]+$/.test(card.id)) {
    art.src = `https://art.hearthstonejson.com/v1/tiles/${card.id}.jpg`;
  }
  const numbers = element("div", "card-stats");
  const stats = card.atk == null ? "" : `${card.atk}/${card.hp}`;
  const cost = card.price == null ? "" : `${card.price}${card.costs_health ? "血" : "金"}`;
  numbers.append(element("span", "", stats), element("span", "", cost));
  tile.dataset.position = position;
  tile.append(art, element("span", "card-name", card.name), numbers);
  return tile;
}

function renderBoard(game) {
  const choosing = game?.phase === "hero_select" || Boolean(game?.options.length);
  const shop = choosing ? game?.options ?? [] : game?.shop ?? [];
  const board = game?.board ?? [];
  const hand = game?.hand ?? [];
  text("shop-label", choosing ? (game?.phase === "hero_select" ? "候选英雄" : "待选卡牌") : "酒馆");
  text("shop-count", game ? shop.length : "");
  text("board-count", `${board.length} / 7`);
  text("hand-count", hand.length);
  for (const [id, cards] of [["shop", shop], ["board", board]]) {
    updateRegion(id, cards, () => Array.from(
      {length: Math.max(7, cards.length)}, (_, index) => makeCard(cards[index], index + 1),
    ));
  }
  updateRegion("hand", hand, () => hand.map((card) => element("li", "", card.name)));
}

function renderEvents(events) {
  text("event-count", events.length ? `${events.length} 条` : "");
  const sourceLabels = {local: "本地", model: "模型", fallback: "规则回退", system: "系统"};
  updateRegion("events", events.map((event) => event.id), () => {
    if (!events.length) return [element("li", "event", "尚无记录")];
    return [...events].reverse().map((event) => {
      const li = element("li", "event");
      li.dataset.source = event.source;
      const message = element("div");
      message.append(element("span", "", event.title), element("span", "event-detail", event.detail));
      li.append(element("span", "event-source", sourceLabels[event.source]), message);
      return li;
    });
  });
}

function showBanner(message) {
  text("banner", message);
  $("banner").hidden = !message;
}

function connection(online) {
  text("server-status", online ? "本地服务在线" : "本地服务未连接");
  $("server-dot").classList.toggle("online", online);
}

function show(state) {
  liveState = state;
  const {game, api, live} = state;
  const runningGame = game && !state.finished;
  const match = !game ? "尚未开局" : state.finished ? (game.placement ? `已结算 · 第 ${game.placement} 名` : "已结算")
    : state.running ? "对局进行中" : "对局已暂停";
  text("match-state", game?.hero ? `${match} · ${game.hero.name}` : match);
  $("pause").disabled = !runningGame || live.active;
  $("start").disabled = live.active;
  $("live-start").hidden = live.active;
  $("live-start").disabled = live.busy;
  $("live-stop").hidden = !live.active;
  $("live-status").hidden = live.status === "等待启动";
  text("live-status", [live.status, live.result].filter(Boolean).join(" · "));
  $("test-vision").disabled = api.pending || live.active;
  $("defend").disabled = !runningGame;
  $("upgrade").disabled = !runningGame;
  text("pause-text", state.running ? "暂停" : "继续");
  const pauseIcon = $("pause-icon");
  const nextIcon = state.running ? "pause" : "play";
  if (pauseIcon?.getAttribute("data-lucide") !== nextIcon) {
    const replacement = element("i");
    replacement.id = "pause-icon";
    replacement.dataset.lucide = nextIcon;
    pauseIcon?.replaceWith(replacement);
  }
  $("clear").hidden = !state.temporary;
  text("temporary", state.temporary ? `第 ${state.temporary[1]} 回合 · ${state.temporary[0]}` : "");
  text("turn", game ? (game.turn || "选英雄") : "—");
  text("gold", game?.gold ?? "—");
  text("health", game ? `${game.health} / ${game.armor}` : "—");
  text("tier", game?.tier ?? "—");
  text("alive", game ? `${game.alive} / 8` : "—");
  $("mode").value = api.mode;
  $("goal").value = state.goal;
  $("delay").value = String(state.delay);
  $("repeat").checked = state.repeat;
  $("test").disabled = busy || api.pending;
  text("api-badge", api.pending ? "请求中" : api.vision_verified ? "图片已验证" : api.verified ? "已连接" : "未连接");
  $("api-badge").classList.toggle("verified", api.verified || api.vision_verified);
  $("key").placeholder = api.has_key ? "已填写 · 留空保留" : "";
  text("calls", `请求 ${api.calls} / ${api.limit}`);
  text("tokens", `Token ${api.input} 入 / ${api.output} 出`);
  text("api-status", api.status);
  if (!initialized) {
    $("base").value = api.base;
    $("model").value = api.model;
    $("limit").value = api.limit;
    $("output-limit").value = api.output_limit;
    initialized = true;
  }
  renderBoard(game);
  renderEvents(state.events);
  updateIcons();
}

async function refresh() {
  const version = latestUpdate;
  if (!busy) {
    try {
      const response = await fetch("/api/state/", {cache: "no-store"});
      if (!response.ok) throw new Error("状态读取失败。");
      const state = await response.json();
      if (!busy && version === latestUpdate) {
        connection(true);
        show(state);
      }
    } catch (error) {
      if (version === latestUpdate) connection(false);
    }
  }
  window.setTimeout(refresh, liveState?.running || liveState?.api.pending ? 260 : 900);
}

async function send(operation, params = {}) {
  if (busy) return;
  busy = true;
  latestUpdate += 1;
  showBanner("");
  let result;
  try {
    const response = await fetch("/api/command/", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-CSRFToken": csrf ?? ""},
      body: JSON.stringify({operation, ...params}),
    });
    if (!response.headers.get("content-type")?.includes("application/json")) {
      throw new Error("操作请求失败，请刷新页面后重试。");
    }
    result = await response.json();
    if (!response.ok) throw new Error(result.error ?? "操作失败。");
    if (["test", "test_vision", "save_api"].includes(operation)) $("key").value = "";
  } catch (error) {
    showBanner(error.message);
    result = null;
  } finally {
    busy = false;
    if (result ?? liveState) show(result ?? liveState);
  }
}

$("start").addEventListener("click", () => send("start"));
$("live-start").addEventListener("click", () => send("live_start"));
$("live-stop").addEventListener("click", () => send("live_stop"));
$("pause").addEventListener("click", () => send(liveState?.running ? "pause" : "resume"));
$("defend").addEventListener("click", () => send("temporary", {goal: "保血"}));
$("upgrade").addEventListener("click", () => send("temporary", {goal: "升本"}));
$("clear").addEventListener("click", () => send("clear"));
$("goal").addEventListener("change", (e) => send("default", {goal: e.target.value}));
$("delay").addEventListener("change", (e) => send("speed", {delay: Number(e.target.value)}));
$("repeat").addEventListener("change", (e) => send("repeat", {enabled: e.target.checked}));
$("mode").addEventListener("change", (e) => send("mode", {mode: e.target.value}));
$("relay").addEventListener("submit", (e) => {
  e.preventDefault();
  const [base, key, model, limit, output] = relayIds.map((id) => $(id).value);
  send(e.submitter?.value ?? "save_api", {base, key, model, limit: Number(limit), output_limit: Number(output)});
});

updateIcons();
refresh();
