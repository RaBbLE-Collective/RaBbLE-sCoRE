// The local app's page: settings menu, conversation, and the yes/no for tool calls. State only.
// The token in the address (after #) is sent with every request; see app_server.py.
const token = location.hash.slice(1);
const $ = (id) => document.getElementById(id);
let state = null;   // the last /api/state
let waiting = [];   // tool calls waiting for a yes or no, oldest first

const call = (path, body) => fetch(path, {
  method: body ? "POST" : "GET",
  headers: { "X-RaBbLE-Token": token },
  body: body ? JSON.stringify(body) : undefined,
});

// make(tag, properties, children): an element, with text set as text so nothing is read as HTML
function make(tag, properties = {}, ...children) {
  const element = Object.assign(document.createElement(tag), properties);
  element.append(...children);
  return element;
}

// Redraw the header and the settings menu from `state`, the last /api/state.
function draw() {
  const { settings, models, turbo } = state;
  const model = models.find((m) => m.key === settings.model);
  $("model-name").textContent = model.name;
  $("model-name").title = model.real;
  $("models").replaceChildren(...["talk", "agent"].flatMap((tier) => [
    make("span", { className: "rabble-menu-head", textContent: tier === "talk" ? "Fast conversation" : "Agent with tools" }),
    ...models.filter((m) => m.tier === tier).map((m) => {
      const item = make("button", { className: "rabble-menu-item", type: "button", title: m.real, disabled: !m.installed },
        make("span", { className: "rabble-menu-text" }, make("b", { textContent: m.name }),
          make("small", { textContent: m.installed ? m.says : "Not downloaded yet." })));
      if (m.key === settings.model) item.setAttribute("aria-current", "true");
      item.onclick = () => change({ model: m.key });
      return item;
    }),
  ]));
  const options = settings.turbo ? model.turbo : model.plain;
  $("contexts").replaceChildren(...options.map((o) => {
    const chip = make("button", { className: "rabble-chip", type: "button", textContent: `${o.context / 1024}k`,
      disabled: !o.fits, title: o.reason || `About ${(o.need_mib / 1024).toFixed(1)} GB of graphics memory` });
    chip.setAttribute("aria-pressed", o.context === settings.context);
    chip.onclick = () => change({ context: o.context });
    return chip;
  }));
  const withDrafter = model.turbo.find((o) => o.context === settings.context);
  $("turbo").textContent = turbo.name;
  $("turbo").disabled = !model.drafter_installed || (!settings.turbo && !withDrafter.fits);
  $("turbo").title = !model.drafter_installed ? "Not downloaded yet."
    : (!settings.turbo && !withDrafter.fits) ? withDrafter.reason : turbo.tip;
  $("turbo").setAttribute("aria-pressed", settings.turbo);
  $("turbo").onclick = () => change({ turbo: !settings.turbo });
  $("show-tps").setAttribute("aria-pressed", settings.tps);
  $("show-tps").onclick = () => change({ tps: !settings.tps });
  if (!settings.tps) $("tps").hidden = true;
  $("note").textContent = model.tier === "agent" ? `It works in ${state.folder} and asks before it runs anything.`
    : settings.context >= 8192 ? `It can read ${state.folder}, and cannot change anything.` : "";
}

// Ask the server for new settings (`wanted`: any of model, context, turbo, tps) and show what it accepted.
async function change(wanted) {
  const switched = wanted.model && wanted.model !== state.settings.model;
  const reply = await (await call("/api/settings", wanted)).json();
  if (reply.settings) state = reply;
  draw();
  if (reply.error) $("note").textContent = reply.error;
  else if (switched) $("chat").replaceChildren();
}

function bubble(who, text = "") {
  const element = make("div", { className: `rabble-chat-bubble ${who}`, textContent: text });
  $("chat").append(element);
  element.scrollIntoView({ block: "end" });
  return element;
}

function ask() {
  $("ask").hidden = !waiting.length;
  if (waiting.length) $("ask-what").textContent = `${waiting[0].tool}\n${JSON.stringify(waiting[0].input, null, 2)}`;
}

function answer(allow) {
  call("/api/answer", { id: waiting.shift().id, allow });
  ask();
}

// Put one line of a turn's stream on the page. `turn` holds the bubbles this turn is writing into.
function show(event, turn) {
  if (event.type === "loading") turn.status.textContent = "Thinking";
  else if (event.type === "text" || event.type === "replace") {
    turn.said ||= bubble("is-entity");
    turn.said.textContent = event.type === "text" ? turn.said.textContent + event.text : event.text;
    turn.said.scrollIntoView({ block: "end" });
  } else if (event.type === "tool") {
    turn.said = null;
    bubble("is-entity", `Using ${event.name}: ${JSON.stringify(event.input).slice(0, 300)}`);
  } else if (event.type === "result" && !event.ok) bubble("is-entity", `That did not work: ${event.summary}`);
  else if (event.type === "ask") { waiting.push(event); ask(); }
  else if (event.type === "tps") { $("tps").hidden = false; $("tps").textContent = `${event.value} tokens a second`; }
  else if (event.type === "error") bubble("is-entity", event.text);
}

// Send the person's words and read the answer, one JSON object a line, until the turn ends.
async function say(text) {
  bubble("is-user", text);
  const turn = { status: bubble("is-entity", "Loading the model"), said: null };
  $("send").disabled = true;
  $("stop").hidden = false;
  try {
    const response = await call("/api/send", { text });
    if (!response.ok) throw new Error((await response.json()).error);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let held = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const lines = (held + value).split("\n");
      held = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        show(event, turn);
        if (event.type !== "loading") turn.status.remove();
      }
    }
  } catch (error) {
    bubble("is-entity", String(error.message || error));
  }
  turn.status.remove();
  waiting = [];
  ask();
  $("send").disabled = false;
  $("stop").hidden = true;
}

$("gear").onclick = () => {
  $("settings").hidden = !$("settings").hidden;
  $("gear").setAttribute("aria-expanded", !$("settings").hidden);
};
$("new").onclick = async () => { if ((await call("/api/new", {})).ok) $("chat").replaceChildren(); };
$("allow").onclick = () => answer(true);
$("deny").onclick = () => answer(false);
$("stop").onclick = () => call("/api/stop", {});
$("say").onsubmit = (event) => {
  event.preventDefault();
  const text = $("text").value.trim();
  if (!text || $("send").disabled) return;
  $("text").value = "";
  say(text);
};
$("text").onkeydown = (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); $("say").requestSubmit(); }
};

call("/api/state").then((response) => response.json()).then((reply) => {
  window.rabbleBoot?.ready();
  if (reply.error) { bubble("is-entity", reply.error); return; }
  state = reply;
  draw();
});
