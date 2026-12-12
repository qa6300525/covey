"""Where a Harness's models come from, in one table.

A Harness is the agent program that runs a task: Claude Code, Codex, DeepSeek Harness
(core/roster.py). A provider is the account, gateway or API that serves its model, each with its own
models and budgets. A provider's models carry its prefix in their ids (``acme/gpt-6-astra``, a gateway's),
so the same model of two providers never collides; a model without one is its Harness's own
provider's. The model selects name a model "Harness · provider · model", the Harness's own provider
left out (Codex · Acme · GPT-6 Astra, Claude Code · Opus 5.5).
"""
from __future__ import annotations

from dataclasses import dataclass

from covey.core import acp_agents, gateways
from covey.core.extensions import ExtensionError, manifests


@dataclass(frozen=True)
class Provider:
    key: str
    harness: str  # The Harness its models run in.
    name: str  # Its name in a model's label; '' for the Harness's own provider.
    prefix: str  # Its model ids' prefix; '' for the Harness's own provider.
    access: str  # Where its sign-in or key lives (docs/harnesses.md).
    menu: str = ""  # Its name in the 换配置 card's provider select, where that is not ``name``.
    # A deployment's source that is its Harness's own login's account (an extension's relay for the account Claude Code signs in
    # with, T786): the menus list the two once, under this provider (core/same_account.py folded).
    own_login: bool = False


CORE_PROVIDERS = (
    # Named for the account it signs in with, not "Claude Code 自带" beside the Harness Claude Code.
    Provider("anthropic", "claude", "", "", "Claude Code 自己的登录（Claude 账号或它配置的网关）", menu="Claude 自带"),
    Provider("openai", "codex", "", "", "Codex 自己的登录"),
    Provider("google", "agy", "", "", "Antigravity 自己的登录（Google 账号，agy 里登录）", menu="Antigravity 自带"),
)
# The model gateways' providers (core/gateways.py) are added by providers(): Codex names the gateway on its
# models (Codex · Acme · GPT-6 Astra); DeepSeek Harness runs only its gateway's, so its ids carry no prefix.

# compat(826a0d9): providers since removed, by their models' prefix, with the name a job still on one of their models
# is told is gone (Claude Code's Kiro 共享网关, TRAE and 豆包; Codex's Magpie; Claude gateway profiles,
# "profile/<id>/<model>"): core/migrate.py retired-topics freezes a topic on one (and takes them out of the launch defaults
# and the recent model choices), so a topic's message never reaches one; backends/claude/bridge.py and
# backends/codex/bridge.py refuse a job queued before, before the Harness starts, and app/launch_models.py offers none of
# their models from a catalog saved before; retire when no topic.json, launch default or model choice names one unfrozen
# (compat_report: retired-provider)
CORE_RETIRED_PREFIXES = {"kiro-shared/": "Kiro 共享网关", "traex/": "TRAE", "doubao/": "豆包", "magpie/": "Magpie",
                         "profile/": "Claude 网关档位"}


def merged(core: tuple, core_retired: dict, found) -> tuple[tuple, dict]:
    """(PROVIDERS, RETIRED_PREFIXES) of the core tables and the enabled extensions' manifests (core/extensions.py),
    the core first and every order kept. A provider on a Harness and prefix the core or another extension has, or a
    retired prefix already listed, raises ExtensionError."""
    providers, retired = list(core), dict(core_retired)
    owners = {(p.harness, p.prefix): "the core" for p in providers} | dict.fromkeys(retired, "the core")
    for extension in found:
        for fields in extension.providers:
            provider = Provider(**fields)
            where = (provider.harness, provider.prefix)
            if where in owners:
                raise ExtensionError(extension.package, f"provider {provider.key!r} on Harness "
                                                f"{provider.harness!r} with prefix {provider.prefix!r} is already "
                                                f"defined by {owners[where]}")
            owners[where] = extension.package
            providers.append(provider)
        for prefix in extension.retired_prefixes:
            if prefix in owners:
                raise ExtensionError(extension.package, f"retired prefix {prefix!r} is already listed by {owners[prefix]}")
            owners[prefix] = extension.package
        retired.update(extension.retired_prefixes)
    return tuple(providers), retired


PROVIDERS, RETIRED_PREFIXES = merged(CORE_PROVIDERS, CORE_RETIRED_PREFIXES, manifests())


def gateway_providers(existing=()):
    """Synthesize a Provider for each ``(gateway, harness)`` pair across codex/claude/agy/dsh, skipping duplicates."""
    seen = {(p.harness, p.prefix) for p in existing if p.prefix}
    found = []
    dsh = gateways.dsh_gateway()
    for gateway in gateways.all_gateways():
        access = gateway.access or f"{gateway.display} 个人密钥"
        for harness in gateway.harnesses:
            if harness == "dsh":
                if gateway is dsh:
                    found.append(Provider(gateway.name, "dsh", "", "", access, menu=gateway.display))
            else:
                if (harness, gateway.prefix) in seen:
                    continue
                seen.add((harness, gateway.prefix))
                found.append(Provider(gateway.name, harness, gateway.display, gateway.prefix, access))
    return found


def acp_providers():
    """One provider of the Harness ``acp`` for each ACP agent of harnesses.json (core/acp_agents.py): its models carry its
    name as a prefix, and its access is its own program's login or key."""
    return [Provider(agent.name, "acp", agent.title, agent.prefix, f"{agent.title} 程序自己的登录或密钥（harnesses.json 的 acp_agents）")
            for agent in acp_agents.agents().values()]


def harness_own_providers(harnesses=None, existing=()):
    """Synthesize a built-in prefix='' provider for each registered Harness (except dsh/acp) without an explicit one."""
    from covey.core import roster

    table = roster.HARNESSES if harnesses is None else harnesses
    have_own = {p.harness for p in existing if not p.prefix}
    out = []
    for harness_name, entry in table.items():
        if harness_name in ("dsh", "acp") or harness_name in have_own:
            continue
        label = entry.title or harness_name
        access = entry.own_access or f"{label} 自己的配置"
        out.append(Provider(harness_name, harness_name, "", "", access))
    return out


def providers():
    """PROVIDERS, synthesized own providers for Harness extensions, the model gateways' providers and the ACP agents'."""
    return (*PROVIDERS, *harness_own_providers(existing=PROVIDERS), *gateway_providers(existing=PROVIDERS), *acp_providers())


def retired_provider(model):
    """The name of the removed provider whose prefix ``model`` carries (RETIRED_PREFIXES), else ''."""
    return next((name for prefix, name in RETIRED_PREFIXES.items() if str(model or "").startswith(prefix)), "")


def retired_provider_notice(name):
    """What a job on removed provider ``name``'s model is told instead of running."""
    return f"本话题的模型来自已下线的供应商「{name}」，不能再用它；请点任务卡上的“🔁 换配置”选择其他模型。"


def missing_gateway(harness, model, native=()) -> str:
    """What a job is told instead of running when ``model`` carries a gateway's prefix (``name/``) that no provider of
    ``harness`` has any more and that is not one of the Harness's own model ids (``native``): the plugin or extension that
    brought the gateway was removed or disabled. '' when the model is fine. Without it the id would go to the Harness's
    own account (OpenAI's, Google's) with the owner's prompt in it."""
    text = str(model or "")
    head, slash, _rest = text.partition("/")
    if not slash or not gateways.NAME.fullmatch(head) or text in native or retired_provider(text):
        return ""
    provider = provider_of(harness, text)
    if provider is not None and provider.prefix:
        return ""
    return (f"本话题的模型（{text}）所属的模型网关插件没有安装或已停用，没有发出去：请到网页「设置 → 插件」装上或启用它，"
            "或点任务卡上的“换配置”换一个模型")


def provider_of(harness, model, table=None):
    """The provider of ``harness``'s model ``model``: the one whose prefix it carries, else the Harness's own;
    None for a Harness the table does not know. ``table``: ``providers()`` as a caller asking for many models (a model
    menu) worked it out once; each call of it asks the plugin cache for the gateways and the ACP agents again."""
    own = None
    for provider in providers() if table is None else table:
        if provider.harness != harness:
            continue
        if provider.prefix and str(model or "").startswith(provider.prefix):
            return provider
        if not provider.prefix and own is None:
            own = provider
    return own


def own_account(harness, environ=None, table=None) -> tuple:
    """The keys of ``harness``'s providers that are its own login's account (T786: one account, one provider on the menus):
    those an extension declares so (``own_login``: a relay or wrapper whose address Covey cannot see), then the gateways
    core/same_account.py finds at the own login's address with its key; () for none. ``table`` as ``provider_of``'s."""
    from covey.core import same_account

    declared = tuple(p.key for p in (providers() if table is None else table)
                     if p.harness == harness and p.prefix and p.own_login)
    return declared + tuple(name for name in same_account.folded(harness, environ) if name not in declared)


def menu_name(provider, harness_title, table=None):
    """The provider as the 换配置 card's provider select names it: its own name, else its Harness's own login
    (Claude 自带) or, for DeepSeek Harness, which runs only its gateway's models, the gateway (``menu``). A Harness's own login
    that is a gateway's account (core/same_account.py ``folded``) is named as that gateway: one account, one name.
    ``table`` as ``provider_of``'s."""
    if provider is None:
        return harness_title
    if not provider.prefix:
        table = providers() if table is None else table
        names = own_account(provider.harness, table=table)
        same = next((p for p in table if p.harness == provider.harness and p.key in names), None) if names else None
        if same is not None and same is not provider:
            return same.menu or same.name or harness_title
    return provider.menu or provider.name or harness_title + " 自带"

