"""Manage user-owned provider enablement and model defaults."""

import argparse
import concurrent.futures
import json

from .. import grants, netpolicy, providerconfig
from ..adapters import Adapter, load_adapters
from ..errors import UsageError
from ..models import list_models, resolve_provider
from ..paths import ADAPTER_DIR


# Every listing is its own subprocess with its own MODELS_TIMEOUT_S, so a
# serial sweep of the registry made the command's worst case the SUM of those
# timeouts -- one provider per thread, any of them uninstalled or slow to
# fetch a catalogue, and nothing printed for minutes. The pool is exactly as
# wide as the ask: a width that counts providers has to be maintained by the
# act of adding a provider, which is precisely the coupling this module
# exists to avoid.
def _models(args: argparse.Namespace, registry: dict[str, Adapter]) -> int:
    """Ask providers what they offer. Never a list afriend made up."""
    names = [args.name] if getattr(args, "name", None) else sorted(registry)
    adapters_to_ask = [resolve_provider(registry, name) for name in names]
    if len(adapters_to_ask) == 1:
        answers = [list_models(adapters_to_ask[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(adapters_to_ask)) as pool:
            answers = list(pool.map(list_models, adapters_to_ask))
    if args.json:
        print(
            json.dumps(
                {
                    "providers": {
                        answer.provider: {
                            "supported": answer.supported,
                            "models": list(answer.models),
                            "error": answer.error,
                        }
                        for answer in answers
                    }
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    for answer in answers:
        if not answer.supported:
            # What is actually known: this adapter declares no listing
            # command. Whether the CLI has one is a claim about the CLI that
            # nothing here checked -- `ollama list` exists, and printing "this
            # CLI has no such command" for it would be exactly the answer from
            # memory that this whole command exists to replace.
            print(f"{answer.provider}\tno model listing: this adapter declares no listing command")
            continue
        if answer.error is not None:
            print(f"{answer.provider}\tunavailable: {answer.error}")
            continue
        for model in answer.models:
            print(f"{answer.provider}\t{model}")
    return 0


def cmd_providers(args: argparse.Namespace) -> int:
    registry = load_adapters(ADAPTER_DIR)
    known = set(registry)
    action = args.provider_command
    if action == "models":
        return _models(args, registry)
    if action == "enable":
        providerconfig.set_enabled(args.name, True, known=known)
    elif action == "disable":
        providerconfig.set_enabled(args.name, False, known=known)
    elif action == "set-model":
        providerconfig.set_model(args.name, args.model, known=known)
    elif action == "clear-model":
        providerconfig.set_model(args.name, None, known=known)
    elif action == "set-ports":
        ports = netpolicy.parse_port_list(args.ports, source="providers set-ports")
        providerconfig.set_ports(args.name, ports, known=known)
    elif action == "clear-ports":
        providerconfig.set_ports(args.name, None, known=known)
    elif action == "set-default-ports":
        ports = netpolicy.parse_port_list(args.ports, source="providers set-default-ports")
        providerconfig.set_ports(None, ports, known=known)
    elif action == "clear-default-ports":
        providerconfig.set_ports(None, None, known=known)
    elif action in {"set-max-tokens", "clear-max-tokens"}:
        tokens = args.tokens if action == "set-max-tokens" else None
        providerconfig.set_max_tokens(args.name, tokens, known=known)
    elif action in {"set-run-max-tokens", "clear-run-max-tokens"}:
        tokens = args.tokens if action == "set-run-max-tokens" else None
        providerconfig.set_max_tokens(None, tokens, known=known)
    elif action in {"allow-external-tools", "deny-external-tools"}:
        allowed = action == "allow-external-tools"
        providerconfig.set_external_tools(args.name, allowed, known=known)
        print(_grant_notice(registry[args.name], allowed))
    elif action != "list":
        raise UsageError(f"unknown providers action: {action!r}")

    if action != "list":
        return 0
    policy = providerconfig.load(known)
    authority = grants.default_run_policy(registry, policy)
    payload: dict[str, object] = {
        "version": providerconfig.CONFIG_VERSION,
        "providers": {
            name: providerconfig.setting_payload(setting)
            for name, setting in sorted(policy.providers.items())
        },
        # The grant a plain `afriend run` would carry for each provider, and
        # its source: this configuration or the default review profile.
        "external_tools": {
            name: {
                "control": registry[name].external_tools,
                "granted": authority.grant_source(name) is not None,
                "source": authority.grant_source(name),
            }
            for name in sorted(policy.providers)
        },
        # What a confined friend may connect to beyond each one's proxy:
        # the base set plus this configuration (`run --allow-port` adds more).
        "base_ports": list(netpolicy.BASE_PORTS),
        "default_ports": list(policy.default_ports),
        # Every run's --max-tokens unless a flag or the profile sets one.
        "run_max_tokens": policy.run_max_tokens,
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for name, setting in sorted(policy.providers.items()):
            state = "enabled" if setting.enabled else "disabled"
            model = setting.model if setting.model is not None else "default"
            extra = f"\tports: +{_ports(setting.ports)}" if setting.ports else ""
            if setting.max_tokens:
                extra += f"\tmax tokens: {setting.max_tokens:,} per run, shared by its friends"
            source = authority.grant_source(name)
            tools = f"granted ({source})" if source else "denied"
            print(
                f"{name}\t{state}\tmodel: {model}{extra}\t"
                f"external tools: {tools} [{registry[name].external_tools}]"
            )
        default = f" +{_ports(policy.default_ports)}" if policy.default_ports else ""
        print(f"confined friends may connect to TCP ports {_ports(netpolicy.BASE_PORTS)}{default}")
        if policy.run_max_tokens:
            print(f"run token budget: {policy.run_max_tokens:,} unless a flag or profile sets one")
    return 0


def _ports(ports: tuple[int, ...] | None) -> str:
    return ",".join(str(port) for port in ports or ())


def _grant_notice(adapter: Adapter, allowed: bool) -> str:
    if not allowed:
        return (
            f"{adapter.name}: standing external-tool grant withdrawn; runs deny it unless "
            "--allow-external-tools or the selected profile grants it"
        )
    note = (
        "it cannot deny them itself, so without a grant it does not run"
        if adapter.external_tools == "uncontrolled"
        else "it would otherwise run with them denied"
    )
    return (
        f"{adapter.name}: every run now lets this provider use its own MCP servers, plugins "
        f"and tools with your credentials ({note}). Withdraw with "
        f"`afriend providers deny-external-tools {adapter.name}`."
    )
