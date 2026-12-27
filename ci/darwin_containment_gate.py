"""Fail the macOS CI job unless each Seatbelt containment test actually passes.

The macOS counterpart of containment_gate.py, loaded explicitly by
assert_darwin_sandbox_tested.sh. Every test in tests/test_sandbox_darwin.py is
named, so a new one cannot be skipped there unnoticed (test_containment_gate
checks the list against what that file collects).
"""

import pytest

from ci.containment_gate import ContainmentEvidence

_DARWIN = "tests/test_sandbox_darwin.py::"

REQUIRED_NODEIDS = (
    "tests/test_sandbox.py::test_a_file_inside_the_workdir_is_readable",
    "tests/test_sandbox.py::test_a_file_outside_the_workdir_is_not_readable",
    *(
        _DARWIN + name
        for name in (
            "test_the_probe_runs_confined_and_reads_only_its_workdir",
            "test_a_mask_hides_its_directory_but_keeps_the_staged_file[writable-workdir]",
            "test_a_mask_hides_its_directory_but_keeps_the_staged_file[read-only-grant]",
            "test_a_mask_with_nothing_kept_cannot_even_be_listed",
            "test_loopback_is_denied_on_a_port_nobody_allowed",
            "test_an_allowed_port_stays_denied_on_loopback_unless_re_allowed",
            "test_allow_port_reaches_a_localhost_server_and_only_that_one",
            "test_a_loopback_proxy_in_the_friends_environment_is_reachable",
            "test_the_server_accepts_on_its_chosen_port_and_the_friend_connects",
            "test_the_server_cannot_listen_on_any_other_port",
            "test_without_a_server_nothing_can_listen",
            "test_ephemeral_loopback_listen_allows_port_zero_while_denying_outbound",
            "test_udp_to_a_loopback_port_nobody_allowed_is_not_delivered",
            "test_udp_to_an_allowed_loopback_port_is_delivered",
            "test_a_confined_friend_can_resolve_its_models_hostname",
        )
    ),
)


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(
        ContainmentEvidence(REQUIRED_NODEIDS), "darwin-containment-evidence"
    )
