# Release checks and recovery

Run `make quality` before pushing the release candidate. This includes
installing an isolated wheel. To test real wake-ups with your model logins,
prepare the receivers and run [the idle checks](../evals/chat/README.md#check-idle-delivery-on-each-harness).
These optional live checks can incur charges.

Merge the reviewed change, then wait for the **push to main** workflow for the
exact merge commit. A successful pull request run covers a different commit.
Check that `VERSION`, the changelog heading, the plugin manifests and both
compatibility packages agree before tagging that commit as `vVERSION`.

The release gate checks all three Linux Python jobs, Windows and five Windows
startup jobs, including the named containment and mutation steps. At least
one macOS pool must run and pass the Seatbelt tests. The other may pass or
remain unassigned. A started job that fails still blocks the release.
See [the checks](../ci/verify_release_ci.py) for exact evidence requirements.
If you tagged before CI finished, retry the workflow once that commit passes.

Each PyPI publication job rechecks CI after its environment approval. Canonical
`afriend`, `adversarial-friends`, and `afriends` publish in that order as separate
jobs. The first two use the existing `pypi` environment, so approval may be
needed separately; `afriends` retains `pypi-afriends`. GitHub release creation
waits for all three. Publisher identities and environment protections must be
configured by the repository/package owner; local tests do not verify OIDC.

Retry failed jobs in the original workflow run while its verified distribution
artifact is available (seven-day retention). Before uploading, the helper reads
the package/version JSON API and compares every existing expected filename's
SHA256 to the original run artifact. Only missing files are staged. Identical
completed uploads require no further upload; mismatched hashes, unknown files,
malformed metadata and network errors stop recovery. A 404 denotes an unpublished
version. Do not rebuild a partially published version and assume its bytes will
match, or enable blind duplicate skipping. An expired artifact or mismatch needs
manual investigation rather than an automatic overwrite.

Index metadata may lag a successful upload. If a retry encounters stale metadata
or a duplicate rejection, wait for the index to expose the uploaded files and
retry the same run; do not rebuild or enable blind duplicate skipping.

The manually dispatched TestPyPI workflow uses the same hash-checked recovery
with its own environments and original artifacts. It permits branch rehearsals;
it does not require push-to-main CI. Neither local quality nor loopback Twine
tests demonstrate actual TestPyPI/production publication or publisher policy.

Reviewer startup CI installs Claude, Codex, Kimi Code, OpenCode, and Pi at
`latest` by default. Optional repository variables `AF_STARTUP_CLAUDE_VERSION`,
`AF_STARTUP_CODEX_VERSION`, `AF_STARTUP_KIMI_VERSION`,
`AF_STARTUP_OPENCODE_VERSION`, and `AF_STARTUP_PI_VERSION` select versions
explicitly. These checks exercise native
startup, canonical help and provider-specific invalid-value diagnostics without
model credentials. They do not establish authenticated review behavior.

A live TestPyPI verification on 2026-10-29
(GitHub Actions run 40801742187,
source commit `5234defbd35972094504b9191371f8acc9a9ffe6`, version `0.13.0`)
recorded successful OIDC publication, remote-byte checks, isolated installation
and completed-upload retry. Production PyPI uses separate identities and was not
exercised by that run.
