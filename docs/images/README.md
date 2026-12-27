# Image Assets

Canonical home for visual assets used by `README.md` and distributed skill
docs.

```
docs/images/
├── brand/
│   ├── afriend-banner.png      (1024×1024, branded mark)
│   ├── afriend-logo-128.png    (derived size)
│   ├── afriend-logo-256.png
│   └── afriend-logo-512.png
└── demo/
    ├── allstar.cast            (live cloud + local multi-provider crossexam + chat watch)
    ├── allstar.gif             (rendered from allstar.cast)
    ├── chat-replay.cast        (asciinema recording of evals/chat/replay.py)
    ├── chat-replay.gif         (rendered from chat-replay.cast)
    ├── export.cast             (asciinema recording of report.md + afriend export)
    ├── export.gif              (rendered from export.cast)
    ├── review.cast             (asciinema recording)
    ├── review.gif              (rendered from review.cast)
    ├── team.gif                (live two-pane Codex + chat watch recording)
    ├── workflow.cast           (asciinema recording)
    └── workflow.gif            (rendered from workflow.cast)
```

The banner is the source of truth; the numbered sizes are derived from it with
`sips -z <n> <n>` and are regenerated rather than edited. The 2048×2048
original is deliberately not committed — a full-resolution PNG of this
illustration runs to several megabytes and the banner is only ever rendered at
README width.

The banner and `afriend-logo-512.png` are stored as 256-colour palette PNGs
(Pillow `quantize(256, method=FASTOCTREE)` with Floyd–Steinberg dithering),
which cuts them to about a fifth of their truecolour size with no visible
difference at display size. Re-quantize after regenerating either one.

**Every image reference in `README.md` uses an absolute
`https://raw.githubusercontent.com/...` URL, never a relative path.** A
relative path resolves only when the README is rendered inside the repository
tree — it breaks on PyPI, in package registries, and anywhere the README is
mirrored or embedded. `tests/test_docs.py`
enforces this.

## Demos

`review.cast` is an excerpt of one real cross-examination by Claude Code and
Codex. The text is the output of `afriend status RUN --watch --details`,
unedited. Waits were shortened and skipped blocks are marked `⋮`. `workflow.cast`
captures bare `afriend`, bare `afriend status`, interactive `afriend resolve -i`
(verifying a real fix in `payments.py`), and `afriend init -i` against a real
run. `team.gif` is one live tmux recording of Codex replying to Claude's finding
in `afriend chat` alongside `afriend chat watch --run --details`.
`chat-replay.cast` captures `python3 evals/chat/replay.py` playing the bundled
three-agent conversation (`codex`, `claude`, `omp`). `export.cast` shows a real run directory, findings-first `report.md`, and
`afriend export` JSON + Markdown table output. `allstar.cast` records a live two-round cross-examination across `codex`,
`opencode`, and local `ollama` (`gemma4:latest`) side-by-side with
`afriend chat watch --run --details` (showing multi-judge `▲ Agreed` and
`⚡ Split` badges). Waits were sped up, pane titles added and local paths
replaced. If you record a new one, check it for local paths and
account names first.

```bash
asciinema play docs/images/demo/review.cast
agg --theme github-dark --font-size 16 --fps-cap 20 --idle-time-limit 9 --last-frame-duration 5 \
    docs/images/demo/review.cast docs/images/demo/review.gif
```

## Regenerating the logos

```bash
for size in 128 256 512; do
  sips -s format png -z "$size" "$size" \
       docs/images/brand/afriend-banner.png \
       --out "docs/images/brand/afriend-logo-${size}.png"
done
```
