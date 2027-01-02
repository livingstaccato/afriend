export default {
  id: "afriend",
  async setup(ctx: any) {
    const active = new Set<any>()
    await ctx.tool.transform((editor: any) => editor.add({
      name: toolName,
      description,
      options: { codemode: false },
      input: {
        type: "object",
        properties: {
          session: { type: "string" },
          from: { type: "string" },
          ...Object.fromEntries(options.map(([name, minimum, maximum]) =>
            [name, { type: "integer", minimum, maximum }])),
        },
        required: ["session"],
        additionalProperties: false,
      },
      execute: async (input: any, context: any) => {
        const sessionID = context.sessionID
        if (!sessionID || context.automation) throw Error("Requires an open OpenCode session.")
        const content = await listen("opencode", sessionID, input, async (text) => {
          await ctx.session.prompt({ sessionID, text })
        }, active)
        return { content }
      },
    }))
    // OpenCode calls these two experimental. If a version drops one, only the
    // notices go: the listening tool above is already registered.
    const label = "afriend chat"
    try {
      await ctx.session.hook("experimental.step", async (event: any) => {
        const text = await unread("opencode", event.sessionID, event.first ? "prompt" : "step")
        if (text) event.messages.push({ text, description: label })
      })
      await ctx.session.hook("experimental.idle", async ({ sessionID }: any) => {
        const text = await unread("opencode", sessionID, "stop")
        if (text) await ctx.session.synthetic({ sessionID, text, description: label })
      })
    } catch {}
    return () => {
      for (const child of active) child.kill()
      active.clear()
    }
  },
}
