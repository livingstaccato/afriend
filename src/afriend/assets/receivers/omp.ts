export default function (pi: any) {
  const look = (ctx: any, moment: "prompt" | "step" | "stop") =>
    unread("omp", ctx.sessionManager.getSessionId(), moment, {
      cwd: ctx.cwd,
      child: Boolean(ctx.sessionManager.getHeader?.()?.parentSession),
    })
  pi.on("before_agent_start", async (_event: any, ctx: any) => {
    const line = await look(ctx, "prompt")
    if (line) return { message: { customType: "afriend", content: line, display: true } }
  })
  pi.on("tool_result", async (_event: any, ctx: any) => {
    const line = await look(ctx, "step")
    if (line) return { additionalContext: line }
  })
  pi.on("session_stop", async (event: any, ctx: any) => {
    if (event.stop_hook_active) return
    const line = await look(ctx, "stop")
    if (line) return { continue: true, additionalContext: line }
  })
}
