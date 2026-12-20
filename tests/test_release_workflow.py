from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
TEST_WORKFLOW = ROOT / ".github" / "workflows" / "test-release.yml"
CHANGELOG = ROOT / "CHANGELOG.md"
VERSION = ROOT / "VERSION"


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8") if WORKFLOW.is_file() else ""


def read_test_workflow() -> str:
    return TEST_WORKFLOW.read_text(encoding="utf-8") if TEST_WORKFLOW.is_file() else ""


def top_level_block(name: str) -> str:
    lines = workflow_text().splitlines()
    marker = f"{name}:"
    try:
        start = lines.index(marker)
    except ValueError:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line and not line.startswith(" "):
            end = index
            break
    return "\n".join(lines[start:end]).rstrip()


def job_block(name: str) -> str:
    lines = workflow_text().splitlines()
    marker = f"  {name}:"
    try:
        start = lines.index(marker)
    except ValueError:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line and not line.startswith(" "):
            end = index
            break
        if line.startswith("  ") and not line.startswith("    "):
            end = index
            break
    return "\n".join(lines[start:end])


def test_release_workflow_is_triggered_only_by_version_tags():
    assert top_level_block("on") == 'on:\n  push:\n    tags: ["v*"]'


def test_test_release_workflow_is_manual_and_testpypi_only():
    text = read_test_workflow()

    assert "workflow_dispatch:" in text
    assert "Build and verify six release artifacts" in text
    assert text.count("repository-url: https://test.pypi.org/legacy/") == 3
    assert "name: testpypi-afriend" in text
    assert "name: testpypi-adversarial-friends" in text
    assert "name: testpypi-afriends" in text
    assert text.count("id-token: write") == 3
    assert "publish-afriend:" in text
    assert "publish-adversarial-friends:" in text
    assert "publish-afriends:" in text
    assert "needs: publish-afriend" in text
    assert "needs: publish-adversarial-friends" in text
    assert text.count("pypa/gh-action-pypi-publish@") == 3
    assert "password:" not in text
    assert "github-release:" not in text


def test_release_workflow_rejects_mismatched_or_unmerged_tags():
    build = job_block("build")

    assert '"${GITHUB_REF_NAME}" = "v${version}"' in build
    assert 'git merge-base --is-ancestor "${GITHUB_SHA}" "origin/main"' in build
    assert "fetch-depth: 0" in build


def test_release_requires_exact_commit_quality_evidence_before_building():
    build = job_block("build")
    gate = build.index("Require successful CI for tagged commit")
    assert gate < build.index("Build and verify six release artifacts")
    assert 'ci/verify_release_ci.py --repository "$GITHUB_REPOSITORY" --sha' in build
    assert "actions: read" in build


def test_current_version_has_nonempty_changelog_section():
    version = VERSION.read_text(encoding="utf-8").strip()
    changelog = CHANGELOG.read_text(encoding="utf-8")
    match = re.search(
        rf"^## {re.escape(version)}\n(?P<body>.*?)(?=^## |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )

    assert match is not None
    assert match.group("body").strip()


def test_release_build_validates_changelog_before_artifact_upload():
    build = job_block("build")

    validation = build.index("Extract and verify release notes")
    upload = build.index("Store release distributions")
    assert validation < upload
    assert "CHANGELOG.md" in build[validation:upload]
    assert "test -s release-notes.md" in build[validation:upload]


def test_release_build_verifies_both_distributions_and_installed_cli():
    build = job_block("build")

    assert "ci/verify_release_distributions.sh dist" in build
    assert "Build and verify six release artifacts" in build


def test_release_build_verifies_the_full_canonical_and_compatibility_set():
    build = job_block("build")

    assert "six release artifacts" in build


def test_release_build_smokes_every_supported_python_before_publish():
    """A tag must not publish a wheel that fails on a declared Python version."""
    build = job_block("build")

    assert "Verify installed wheel on supported Python versions" in build
    assert "for python_version in 3.11 3.12 3.13; do" in build
    assert 'uv python install "${python_version}"' in build
    assert 'uv venv --python "${python_version}"' in build


def test_release_workflow_keeps_publish_identity_out_of_build_job():
    text = workflow_text()
    build = job_block("build")
    publish = job_block("publish")
    alias = job_block("publish-afriends")
    release = job_block("github-release")

    assert "permissions:\n  contents: read" in text
    assert text.count("id-token: write") == 3
    assert "id-token: write" not in build
    assert "id-token: write" not in release
    assert "needs: build" in publish
    assert "name: pypi" in publish
    assert "id-token: write" in publish
    assert "pypa/gh-action-pypi-publish@" in publish
    assert "password:" not in publish
    assert "skip-existing:" not in publish
    assert "needs: publish-adversarial-friends" in alias
    assert "name: pypi-afriends" in alias
    assert "id-token: write" in alias
    assert "password:" not in alias
    assert "skip-existing:" not in alias


def test_release_workflow_publishes_canonical_before_compatibility_distributions():
    publish = job_block("publish")
    former = job_block("publish-adversarial-friends")
    alias = job_block("publish-afriends")

    assert "Publish afriend to PyPI" in publish
    assert "Publish adversarial-friends to PyPI" in former
    assert "needs: publish" in former
    assert "needs: publish-adversarial-friends" in alias
    assert publish.count("pypa/gh-action-pypi-publish@") == 1
    assert former.count("pypa/gh-action-pypi-publish@") == 1
    assert alias.count("pypa/gh-action-pypi-publish@") == 1
    assert "publish/afriend" in publish
    assert "publish/adversarial-friends" in former
    assert "publish/afriends" in alias


def test_github_release_uses_published_artifact_and_changelog():
    text = workflow_text()
    release = job_block("github-release")

    assert text.count("name: python-package-distributions") == 5
    assert "needs: publish-afriends" in release
    assert "contents: write" in release
    assert "CHANGELOG.md" in release
    assert "gh release create" in release
    assert "dist/*" in release
    assert release.count('--title "${GITHUB_REF_NAME}"') == 2
    assert 'title "afriend ${version}"' not in release


def test_retries_verify_existing_bytes_before_skipping_an_upload():
    for name in ("publish", "publish-adversarial-friends", "publish-afriends"):
        block = job_block(name)
        assert block.index("Recheck CI after approval") < block.index("ci/prepare_publish.py")
        assert "actions: read" in block
        assert block.index("ci/prepare_publish.py") < block.index("pypa/gh-action-pypi-publish@")
        assert "steps.prepare.outputs.pending == 'true'" in block
        assert "--index-url https://pypi.org" in block
        assert "skip-existing:" not in block
        assert "persist-credentials: false" in block
    test = read_test_workflow()
    assert test.count("ci/prepare_publish.py") == 3
    assert test.count("steps.prepare.outputs.pending == 'true'") == 3
    assert test.count("--index-url https://test.pypi.org") == 3


def test_linux_ci_executes_the_full_mutation_gate():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    mutation = text.index("name: mutation-probe")
    assert text.index("name: pytest") < mutation < text.index("name: assert containment tests ran")
    assert "run: make mutation-probe" in text


def test_every_action_is_pinned_to_a_full_commit_sha():
    references = re.findall(r"^\s*uses:\s+[^@\s]+@([^\s#]+)", workflow_text(), re.MULTILINE)

    assert references
    assert all(re.fullmatch(r"[0-9a-f]{40}", reference) for reference in references)


def test_release_and_test_release_checkouts_pin_github_sha():
    for text in (workflow_text(), read_test_workflow()):
        checkouts = re.findall(
            r"uses:\s+actions/checkout@[^\n]+\n\s+with:\n(?:\s+[^\n]+\n)*",
            text,
        )
        assert checkouts
        for block in checkouts:
            assert "ref: ${{ github.sha }}" in block, block


@pytest.mark.external
@pytest.mark.posix_only(reason="runs a POSIX shell script, which Windows cannot execute")
def test_wheel_asset_verifier_ignores_stale_intermediate_assets():
    """A deleted asset in setuptools' build/lib must not leak into a wheel."""
    stale_asset = ROOT / "build/lib/afriend/assets/SKILL.md"
    stale_asset.parent.mkdir(parents=True, exist_ok=True)
    stale_asset.write_text("stale legacy asset\n", encoding="utf-8")
    try:
        completed = subprocess.run(
            ["bash", "ci/verify_wheel_assets.sh"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        stale_asset.unlink(missing_ok=True)

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize(
    "script",
    ["verify_wheel_assets.sh", "verify_wheel_install.sh", "verify_release_distributions.sh"],
)
def test_wheel_builds_never_share_the_checkouts_build_directory(script):
    """Two builds through <project>/build race under `pytest -n auto`: one
    deletes files the other is still packing. Every wheel is built into a
    build directory of its own, or from an sdist, which uv unpacks into a
    private temporary directory."""
    text = (ROOT / "ci" / script).read_text(encoding="utf-8")
    joined = text.replace("\\\n", " ")
    wheel_builds = [
        line for line in joined.splitlines() if "uv build" in line and "--wheel" in line
    ]

    assert wheel_builds
    for line in wheel_builds:
        assert "--build-base=" in line or ".tar.gz" in line, line
    assert 'rm -rf "$repo/build"' not in text
