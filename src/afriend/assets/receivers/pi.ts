import { Type } from "@earendil-works/pi-ai"

export default function (pi: any) {
  const active = new Set<any>()
  pi.on("session_shutdown", () => {
    for (const child of active) child.kill()
    active.clear()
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
