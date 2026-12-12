#!/usr/bin/env python3
"""Auto-generate the protocol reference block inside ``docs/plugin-protocol.md`` from live code constants.

    python3 -B scripts/plugin_schema_doc.py --write   # refresh docs/plugin-protocol.md in place
    python3 -B scripts/plugin_schema_doc.py --check   # exit 1 if docs/plugin-protocol.md is out of date

Single source of truth (standard library only): reads ``covey/core/plugin_manifest.py``,
``covey/core/plugin_schema.py``, ``covey/core/plugin_rpc.py``, ``covey/service/plugin_dev.py`` and the
host/plugin RPC catalogs in ``supervisor.py``, ``subprocess_adapter.py`` and ``web_plugins.py``.
"""
from __future__ import annotations

import difflib
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Never require site-specific extensions just to inspect core protocol constants.
os.environ.setdefault("COVEY_EXTENSIONS", "")

from covey.app.channels import subprocess_adapter  # noqa: E402
from covey.app.plugins import supervisor  # noqa: E402
from covey.app.web import web_plugins  # noqa: E402
from covey.core import plugin_manifest as pm  # noqa: E402
from covey.core import plugin_rpc as pr  # noqa: E402
from covey.core import plugin_schema as ps  # noqa: E402
from covey.core import plugin_store as pst  # noqa: E402
from covey.service import plugin_dev as pd  # noqa: E402

DOC_PATH = ROOT / "docs" / "plugin-protocol.md"
BEGIN = "<!-- plugin-schema:begin (scripts/plugin_schema_doc.py --write) -->"
END = "<!-- plugin-schema:end -->"


def _code_list(items) -> str:
    return "、".join(f"`{item}`" for item in items)


def _sorted_code(items) -> str:
    return _code_list(sorted(items))


def _md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        safe = [str(cell).replace("|", "\\|").replace("\n", " ") for cell in row]
        out.append("| " + " | ".join(safe) + " |")
    return out


def _collect_rpc_rows(attr: str) -> list[list[str]]:
    sources = (
        ("`covey/app/plugins/supervisor.py`", supervisor),
        ("`covey/app/channels/subprocess_adapter.py`", subprocess_adapter),
        ("`covey/app/web/web_plugins.py`", web_plugins),
    )
    rows: list[list[str]] = []
    seen: set[str] = set()
    for label, mod in sources:
        mapping = getattr(mod, attr, {})
        for method, desc in mapping.items():
            if method in seen:
                continue
            seen.add(method)
            rows.append([f"`{method}`", label, desc])
    return rows


def render_block() -> str:
    """Render the generated markdown section between BEGIN and END markers."""
    lines: list[str] = [
        "### 清单顶层键与全局上限",
        "",
        f"清单文件固定名为 `{pm.MANIFEST_FILENAME}`，`manifest_version` 固定为 `{pm.MANIFEST_VERSION}`，"
        f"当前协议版本 `PLUGIN_PROTOCOL_VERSION = {pm.PLUGIN_PROTOCOL_VERSION}`。",
        "",
        f"- 顶层允许键（共 {len(pm.TOP_KEYS)} 个）：{_sorted_code(pm.TOP_KEYS)}",
        f"- 市场索引回环核验字段（共 {len(pm.INDEX_MATCH_FIELDS)} 个）：{_code_list(pm.INDEX_MATCH_FIELDS)}",
        f"- 能力槽集合（`CAPABILITY_SLOTS`，共 {len(pm.CAPABILITY_SLOTS)} 个）：{_code_list(pm.CAPABILITY_SLOTS)}",
        f"- `contributes` 已识别键（`KNOWN_CONTRIBUTES_KEYS`，共 {len(pm.KNOWN_CONTRIBUTES_KEYS)} 个）："
        f"{_sorted_code(pm.KNOWN_CONTRIBUTES_KEYS)}",
        "",
    ]

    limit_rows = [
        ["`MAX_MANIFEST_BYTES`", f"{pm.MAX_MANIFEST_BYTES} B（{pm.MAX_MANIFEST_BYTES // 1024} KiB）", "清单文件体积上限"],
        ["`MAX_NAME_CHARS` / `MAX_DESCRIPTION_CHARS`", f"{pm.MAX_NAME_CHARS} / {pm.MAX_DESCRIPTION_CHARS} 字符", "插件名称与简介上限"],
        ["`MAX_RISK_NOTICE_CHARS`", f"{pm.MAX_RISK_NOTICE_CHARS} 字符", "非官方协议插件风险说明上限"],
        ["`MAX_SECRETS`", f"{pm.MAX_SECRETS} 项", "单插件最多声明的密封密钥数"],
        ["`MAX_SKILL_DESCRIPTION_BYTES` / 总预算警戒线", f"{pm.MAX_SKILL_DESCRIPTION_BYTES} B / {pst.SKILL_BUDGET_WARN_BYTES} B", "单条技能描述上限与总预算提示线"],
        ["`MAX_SETTINGS_CHECK_TIMEOUT`", f"{pm.MAX_SETTINGS_CHECK_TIMEOUT} 秒", "`settings_check.timeout_seconds` 上限"],
        ["`MAX_WORKBENCH_ENTRIES` / `MAX_SETTINGS_PAGES`", f"{pm.MAX_WORKBENCH_ENTRIES} / {pm.MAX_SETTINGS_PAGES}", "工作台入口与设置子页数量上限"],
        ["`MAX_DETAIL_ROWS` / `MAX_DETAIL_ROW_FIELDS`", f"{pm.MAX_DETAIL_ROWS} 行 / 每行 {pm.MAX_DETAIL_ROW_FIELDS} 字段", "详情页就地编辑配置行上限"],
        ["`MAX_AUTH_TRACKS`", f"{pm.MAX_AUTH_TRACKS} 条", "多轨登录轨道上限"],
        ["`MAX_HOST_DIRS`", f"{pm.MAX_HOST_DIRS} 个", "允许请求的本机家目录子目录上限"],
        ["`MAX_MODEL_GATEWAYS` / `MAX_GATEWAY_ADAPTER_TIMEOUT`", f"{pm.MAX_MODEL_GATEWAYS} 条 / {pm.MAX_GATEWAY_ADAPTER_TIMEOUT} 秒", "模型网关条目数与适配器短命令超时上限"],
        ["`MAX_TURN_ENV`", f"{pm.MAX_TURN_ENV} 个", "`turn_relay` 额外注入环境变量上限"],
    ]
    lines.extend(_md_table(["常量", "上限", "说明"], limit_rows))
    lines.append("")

    lines.extend([
        "### 运行载体、能力槽字段与枚举白名单",
        "",
    ])
    slot_rows = [
        ["`engines`", _sorted_code(pm.ENGINES_KEYS), f"`plugin_protocol = {pm.PLUGIN_PROTOCOL_VERSION}`"],
        ["`runtime`", _sorted_code(pm.RUNTIME_KEYS), f"载体：{_code_list(pm.RUNTIME_KINDS)}；激活：{_code_list(pm.ACTIVATION_MODES)}"],
        ["`contributes.channel`", _sorted_code(pm.CHANNEL_KEYS), f"`format`：{_code_list(pm.CHANNEL_FORMATS)}；`asks`：{_code_list(pm.CHANNEL_ASK_MODES)}"],
        ["`contributes.channel.capabilities`", _sorted_code(pm.CHANNEL_CAPABILITY_KEYS), f"共 {len(pm.CHANNEL_CAPABILITY_KEYS)} 个允许键（与 `ChannelCapabilities` 一一对应）"],
        ["`contributes.connector`", _sorted_code(pm.CONNECTOR_KEYS), f"子能力：{_sorted_code(pm.CONNECTOR_CAPABILITY_KEYS)}"],
        ["`contributes.declarative`", _sorted_code(pm.DECLARATIVE_KEYS), f"技能键：{_sorted_code(pm.SKILL_SPEC_KEYS)}；作用域：{_sorted_code(pm.SCOPES_ALLOWED)}"],
        ["`contributes.mcp_servers[]`", _sorted_code(pm.MCP_SERVER_KEYS), f"`env_keys` 白名单：{_code_list(pm.MCP_ENV_KEYS)}"],
        ["`contributes.acp_agent`", _sorted_code(pm.ACP_AGENT_KEYS), f"`permission`：{_code_list(pm.ACP_PERMISSIONS)}；`verified`：{_code_list(pm.ACP_VERIFIABLE)}"],
        ["`contributes.quota_source`", _sorted_code(pm.QUOTA_SOURCE_KEYS), f"间隔 {pm.MIN_QUOTA_INTERVAL}..{pm.MAX_QUOTA_INTERVAL}s，超时上限 {pm.MAX_QUOTA_TIMEOUT}s"],
        ["`contributes.model_gateways[]`（`gateway`）", _sorted_code((pm.MODEL_GATEWAY_PLUGIN_KEYS | pm.MODEL_GATEWAY_FIELDS) - {"activate_when", "turn_env"}), f"`mode`：{_code_list(pm.MODEL_GATEWAY_MODES)}"],
        ["`contributes.model_gateways[]`（`turn_relay`）", _sorted_code(pm.TURN_RELAY_KEYS), f"`activate_when`：{_sorted_code(pm.ACTIVATE_WHEN_KEYS)}；路径占位：{_code_list(pm.GATEWAY_PATH_PLACEHOLDERS)}"],
        ["`model_gateways[].adapter`", _sorted_code(pm.GATEWAY_ADAPTER_KEYS), f"`supports`：{_code_list(pm.GATEWAY_ADAPTER_CALLS)}"],
        ["`contributes.background_monitor`", _sorted_code(pm.BACKGROUND_MONITOR_KEYS), "须配常驻 `runtime`；发系统告警须同时声明 `permissions.system_alerts`"],
        ["`contributes.workbench[]`", _sorted_code(pm.WORKBENCH_ENTRY_KEYS), f"模板：{_code_list(pm.WORKBENCH_TEMPLATES)}；角标：{_code_list(pm.WORKBENCH_BADGE_MODES)}"],
        ["`contributes.workbench[].capabilities`", _sorted_code(pm.WORKBENCH_CAPABILITY_KEYS), f"禁用键：{_sorted_code(pm.WORKBENCH_FORBIDDEN_KEYS)}"],
        ["`contributes.settings_pages[]`", _sorted_code(pm.SETTINGS_PAGE_KEYS), "`replaces` 允许：`''` / `'proxy'`"],
        ["`contributes.detail_rows[]`", _sorted_code(pm.DETAIL_ROW_KEYS), "引用 `configuration` 里的叶子字段路径"],
        ["`auth`", _sorted_code(pm.AUTH_KEYS), f"`mode`：{_code_list(pm.AUTH_MODES)}；步骤：{_code_list(pm.AUTH_STEP_KINDS)}"],
        ["`auth.tracks[]`", _sorted_code(pm.AUTH_TRACK_KEYS), f"登录态：{_code_list(pm.AUTH_STATES)}；错因：{_code_list(pm.AUTH_ERROR_KINDS)}"],
        ["`secrets[]`", _sorted_code(pm.SECRET_SPEC_KEYS), "`managed_by` 须为 `user` 或 `auth`"],
        ["`settings_check`", _sorted_code(pm.SETTINGS_CHECK_KEYS), "每分钟最多 6 次，结果经脱敏返回"],
        ["`permissions`", _sorted_code(pm.PERMISSIONS_KEYS), f"风险：{_code_list(pm.RISK_LEVELS)}；写确认：{_code_list(pm.WRITE_CONFIRMATIONS)}"],
        ["`permissions.host_dirs[]`", _sorted_code(pm.HOST_DIR_KEYS), f"禁止目录根：{_sorted_code(pm.HOST_DIR_DENIED_ROOTS)}"],
    ]
    lines.extend(_md_table(["区域", "允许键", "枚举与约束"], slot_rows))
    lines.append("")
    lines.append(f"- 工作台与设置页图标白名单（`WORKBENCH_ICONS`，共 {len(pm.WORKBENCH_ICONS)} 个）：{_code_list(pm.WORKBENCH_ICONS)}")
    lines.append(f"- 8 态运行状态（`RUN_STATUSES`）：{_code_list(pm.RUN_STATUSES)}")
    lines.append("")

    lines.extend([
        "### 受限 JSON Schema 配置表单子集",
        "",
        f"配置声明（`configuration`）由 `covey/core/plugin_schema.py` 校验，最多 1 层嵌套分组对象，总体积不超过 `{ps.MAX_SCHEMA_BYTES}` B。",
        "",
    ])
    schema_rows = [
        ["允许标量类型", _sorted_code(ps.ALLOWED_SCALAR_TYPES), "外加叶子对象 `type: \"object\", format: \"model_binding\"`"],
        ["允许字符串 `format`", _sorted_code(ps.ALLOWED_STRING_FORMATS), "其余格式一律拒绝"],
        ["根节点 / 分组节点键", _sorted_code(ps.ALLOWED_ROOT_KEYS), "禁止 `additionalProperties: true`"],
        ["叶子字段允许键", _sorted_code(ps.ALLOWED_FIELD_KEYS), f"`array.items` 允许键：{_sorted_code(ps.ALLOWED_ITEMS_KEYS)}"],
        ["显式禁用关键字", _sorted_code(ps.FORBIDDEN_KEYWORDS), "防止任意脚本、递归引用或 HTML 注入"],
        ["字段与长度上限", f"顶层 {ps.MAX_TOP_FIELDS} / 分组 {ps.MAX_GROUP_FIELDS} / 数组 {ps.MAX_ARRAY_ITEMS}×{ps.MAX_ARRAY_ITEM_CHARS}", f"字符串默认 {ps.DEFAULT_STRING_MAX}，textarea 上限 {ps.TEXTAREA_STRING_MAX}"],
    ]
    lines.extend(_md_table(["规则项", "允许或限制集合", "说明"], schema_rows))
    lines.append("")

    lines.extend([
        "### 双向 NDJSON JSON-RPC 2.0 方法与通知清单",
        "",
        f"传输常量：`PROTOCOL_VERSION = {pr.PROTOCOL_VERSION}`，单帧上限 `{pr.MAX_LINE_BYTES}` B（4 MiB），"
        f"写队列上限 `{pr.WRITE_QUEUE_SIZE}`，默认写超时 `{pr.DEFAULT_WRITE_TIMEOUT}s`，"
        f"握手超时 `{pr.DEFAULT_READY_TIMEOUT}s`，RPC 默认超时 `{pr.DEFAULT_RPC_TIMEOUT}s`，"
        f"`shutdown` 宽限 `{pr.SHUTDOWN_GRACE_SECONDS}s`，`SIGTERM` 宽限 `{pr.TERM_GRACE_SECONDS}s`，"
        f"登录失效退出码 `EXIT_AUTH = {pr.EXIT_AUTH}`。",
        "",
        "#### 宿主调用插件（Request）",
        "",
    ])
    lines.extend(_md_table(["方法名", "归属模块", "职责"], _collect_rpc_rows("HOST_TO_PLUGIN_RPCS")))
    lines.append("")
    lines.extend(["#### 宿主推送给插件（Notification）", ""])
    lines.extend(_md_table(["通知名", "归属模块", "职责"], _collect_rpc_rows("HOST_TO_PLUGIN_NOTIFICATIONS")))
    lines.append("")
    lines.extend(["#### 插件调用宿主（Request）", ""])
    lines.extend(_md_table(["方法名", "归属模块", "职责"], _collect_rpc_rows("PLUGIN_TO_HOST_RPCS")))
    lines.append("")
    lines.extend(["#### 插件推送给宿主（Notification）", ""])
    lines.extend(_md_table(["通知名", "归属模块", "职责"], _collect_rpc_rows("PLUGIN_TO_HOST_NOTIFICATIONS")))
    lines.append("")

    lines.extend(["### 标准错误码与子进程环境隔离", ""])
    err_rows = [[f"`{code}`", f"`{sym}`", f"`{kind}`", desc] for code, sym, kind, desc in pr.RPC_ERROR_CODES]
    lines.extend(_md_table(["错误码", "常量名", "kind", "含义"], err_rows))
    lines.append("")
    env_rows = [
        ["宿主注入变量", _code_list(pr.INJECTED_ENV_KEYS)],
        ["安全透传白名单", _sorted_code(pr.SAFE_PASSTHROUGH) + "（以及全部 `LC_*`）"],
        ["精确剥离变量", _sorted_code(pr.STRIPPED_EXACT)],
        ["按前缀剥离", _code_list(f"{p}*" for p in pr.STRIPPED_PREFIXES)],
        ["按后缀剥离（防密钥泄露）", _code_list(f"*{s}" for s in pr.SECRET_SUFFIXES)],
    ]
    lines.extend(_md_table(["类别", "变量规则"], env_rows))
    lines.append("")

    lines.extend(["### 内置脚手架模板与静态/黑盒校验规则", ""])
    tpl_rows = [
        [
            f"`{name}`",
            pd.TEMPLATE_META[name]["runtime"],
            pd.TEMPLATE_META[name]["activation"],
            _code_list(pd.TEMPLATE_META[name]["slots"]),
            pd.TEMPLATE_META[name]["summary"],
        ]
        for name in pd.TEMPLATES
    ]
    lines.extend(_md_table(["模板名", "载体", "激活方式", "覆盖能力槽", "适用场景"], tpl_rows))
    lines.append("")
    rule_rows = [
        [f"`{row['id']}`", row["level"], f"`{row['validator']}`", row["summary"]]
        for row in pd.VALIDATION_RULES
    ]
    lines.extend(_md_table(["规则 ID", "级别", "校验入口", "检查内容"], rule_rows))
    return "\n".join(lines) + "\n"


def update_text(current: str) -> str:
    """Replace the marked section inside ``current`` with freshly generated protocol tables."""
    if BEGIN not in current or END not in current:
        raise ValueError(f"docs/plugin-protocol.md 缺少标记区间 {BEGIN} .. {END}")
    head, _, rest = current.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return f"{head}{BEGIN}\n{render_block()}{END}{tail}"


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["--write"], ["--check"]):
        print("用法：python3 -B scripts/plugin_schema_doc.py --write | --check", file=sys.stderr)
        return 2
    current = DOC_PATH.read_text(encoding="utf-8")
    updated = update_text(current)
    if args == ["--write"]:
        DOC_PATH.write_text(updated, encoding="utf-8")
        print(f"已更新 {DOC_PATH.relative_to(ROOT)}")
        return 0
    if current == updated:
        return 0
    diff = difflib.unified_diff(
        current.splitlines(keepends=True),
        updated.splitlines(keepends=True),
        fromfile="docs/plugin-protocol.md (当前)",
        tofile="docs/plugin-protocol.md (期望)",
    )
    sys.stdout.writelines(diff)
    print("\n协议文档已过期，请运行：python3 -B scripts/plugin_schema_doc.py --write", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
