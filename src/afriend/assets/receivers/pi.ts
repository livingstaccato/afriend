import { Type } from "@earendil-works/pi-ai"

export default function (pi: any) {
  const active = new Set<any>()
  pi.on("session_shutdown", () => {
    for (const child of active) child.kill()
    active.clear()
  })
  const note = (content: string) => ({ customType: "afriend", content, display: true })
  const look = (ctx: any, moment: "prompt" | "step" | "stop") =>
    unread("pi", ctx.sessionManager.getSessionId(), moment, { cwd: ctx.cwd })
  pi.on("before_agent_start", async (_event: any, ctx: any) => {
    const line = await look(ctx, "prompt")
    if (line) return { message: note(line) }
  })
  pi.on("turn_end", async (event: any, ctx: any) => {
    // Without tool results the run is ending, which is the next handler's.
    if (event.outcome !== "completed" || !event.toolResults.length) return
    const line = await look(ctx, "step")
    if (line) return { entries: [...event.entries, { type: "custom_message", ...note(line) }] }
  })
  pi.on("agent_before_settle", async (event: any, ctx: any) => {
    const line = await look(ctx, "stop")
    if (line) {
      return { entries: [...event.entries, { type: "custom_message", ...note(line) }], continue: true }
    }
  })
  pi.registerTool({
    name: toolName,
    label: "afriend · Listen",
    description,
    parameters: Type.Object({
      session: Type.String(),
      from: Type.Optional(Type.String()),
      ...Object.fromEntries(options.map(([name, minimum, maximum]) =>
        [name, Type.Optional(Type.Integer({ minimum, maximum }))])),
    }),
    async execute(_id: string, input: any, _signal: any, _update: any, ctx: any) {
      const session = ctx.sessionManager.getSessionId()
      const text = await listen("pi", session, input, async (line) => {
        if (ctx.sessionManager.getSessionId() !== session) throw Error("Session changed.")
        await pi.sendUserMessage(line, { deliverAs: "followUp" })
      }, active)
      return { content: [{ type: "text", text }], details: {} }
    },
  })
}
