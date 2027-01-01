// rabble_gate.ts: the only fence around a `pi` session. pi runs any tool without asking, so every
// call is sent to the sCoRE engine (orchestra/pi_backend.py) as a yes/no question, and the engine
// decides: by itself for a harmless look inside the folder, otherwise by asking the Observer.
// It fails closed: no one to ask, or anything going wrong, blocks the call.

// a local model is untrusted: the engine asks the Observer for every shell command, since one cannot
// be judged by its path
const TOOLS = new Set(["read", "grep", "find", "ls", "edit", "write", "bash"]);
// the engine refuses to use a session whose gate has not said this
const READY = "rabble-gate-ready";

// called by pi when it loads the extension; registers the two handlers
export default function (pi) {
  pi.on("session_start", async (_event, ctx) => {
    ctx.ui.notify(READY, "info");
  });

  pi.on("tool_call", async (event, ctx) => {
    if (!TOOLS.has(event.toolName)) {
      return { block: true, reason: `the ${event.toolName} tool is not available to a local model` };
    }
    if (!ctx.hasUI) {
      return { block: true, reason: "nobody can approve this call" };
    }
    // the title carries the call, as JSON, to the engine
    const call = JSON.stringify({ id: event.toolCallId, tool: event.toolName, input: event.input });
    const approved = await ctx.ui.confirm(call, "rabble-gate");
    if (!approved) {
      return { block: true, reason: "The Observer declined this call. Do not try it again. Say what you wanted to do and stop." };
    }
  });
}
