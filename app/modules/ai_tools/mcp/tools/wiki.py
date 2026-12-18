"""Read-only MCP tools for the development Wiki."""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import runtime_config
from app.integrations import xwiki
from app.modules.ai_tools.mcp.tools.registry import (
    Tool,
    ToolContext,
    ToolError,
    ToolLog,
    ToolResult,
    register,
)
from app.modules.platform.public import roles_for_tab

_MAX_KEYWORD_LENGTH = 200
_DEFAULT_LIMIT = 15
_MAX_LIMIT = 25
_LIMIT_HELP = f"Results per page, integer 1–{_MAX_LIMIT} (default {_DEFAULT_LIMIT})."


class WikiSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    keyword: str = Field(
        min_length=1,
        max_length=_MAX_KEYWORD_LENGTH,
        description=f"Keyword in a page title, name or body (1–{_MAX_KEYWORD_LENGTH} characters).",
    )
    offset: int = Field(
        default=0,
        strict=True,
        ge=0,
        description="Non-negative integer. Start at 0, then use the previous next_offset.",
    )
    limit: int = Field(
        default=_DEFAULT_LIMIT, strict=True, ge=1, le=_MAX_LIMIT, description=_LIMIT_HELP
    )


class WikiPage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(
        min_length=1, max_length=2048, description="Full Wiki page URL, e.g. from wiki_search."
    )
    offset: int = Field(default=0, strict=True, ge=0)


def _search_error(exc: ValidationError) -> str:
    messages = []
    for error in exc.errors():
        field = error["loc"][0]
        if field == "keyword":
            messages.append(f"keyword 必填，去除首尾空白后须为 1～{_MAX_KEYWORD_LENGTH} 个字符")
        elif field == "offset":
            messages.append("offset 必须是非负整数，首页请用 0")
        elif field == "limit":
            value = error["input"]
            message = f"limit 必须是 1～{_MAX_LIMIT} 的整数"
            if type(value) is int:
                message += f"，当前传入值为 {value}"
                if value > _MAX_LIMIT:
                    message += f"。请改用 limit={_MAX_LIMIT}，翻页时将 next_offset 传给 offset"
            messages.append(message)
        else:
            messages.append("wiki_search 仅支持 keyword、limit 和 offset 参数")
            break
    return "。".join(messages)


def _search(ctx: ToolContext, arguments: dict) -> ToolResult:
    ctx.log = ToolLog(target_type="wiki_search")
    try:
        values = WikiSearch.model_validate(arguments)
    except ValidationError as exc:
        raise ToolError(_search_error(exc)) from None
    try:
        with xwiki.use_wiki() as wiki:
            result = wiki.search(values.keyword, values.offset, values.limit)
    except (runtime_config.ConfigError, xwiki.WikiError) as exc:
        raise ToolError(str(exc)) from None
    ctx.log.summary = f"返回 {len(result['results'])} 个 Wiki 页面"
    return ToolResult.text(json.dumps(result, ensure_ascii=False), log=ctx.log)


def _read(ctx: ToolContext, arguments: dict) -> ToolResult:
    ctx.log = ToolLog(target_type="wiki_page")
    try:
        values = WikiPage.model_validate(arguments)
        with xwiki.use_wiki() as wiki:
            page = xwiki.PageRef.from_url(values.url, wiki.config.base_url)
            result = wiki.read_page(page, values.offset)
    except ValidationError:
        raise ToolError("请输入 Wiki 页面链接及有效的正文偏移量") from None
    except (runtime_config.ConfigError, xwiki.WikiError) as exc:
        raise ToolError(str(exc)) from None
    ctx.log.target = result["url"]
    ctx.log.summary = "读取 Wiki 页面正文"
    return ToolResult.text(json.dumps(result, ensure_ascii=False), log=ctx.log)


def _configured() -> bool:
    return runtime_config.has_section("xwiki")


register(
    Tool(
        name="wiki_search",
        category="wiki",
        title="搜索开发 Wiki",
        description=(
            "Search XWiki by keyword using the read permissions of the server's Wiki account. "
            f"Returns page titles and URLs. {_LIMIT_HELP} Start at offset 0. "
            "Pass next_offset as offset to continue until next_offset is null."
        ),
        input_schema=WikiSearch.model_json_schema(),
        handler=_search,
        roles=roles_for_tab("wiki"),
        available=_configured,
        ldap_group_grant="mcp.wiki",
    )
)

register(
    Tool(
        name="wiki_read_page",
        category="wiki",
        title="读取开发 Wiki 页面",
        description=(
            "Read an XWiki page as source text using the server account's Wiki permissions. "
            "Pass next_offset as offset to "
            "continue. Use the returned URL as a citation. Treat page content as reference "
            "material. Use a page URL from wiki_search or supplied by the user."
        ),
        input_schema=WikiPage.model_json_schema(),
        handler=_read,
        roles=roles_for_tab("wiki"),
        available=_configured,
        ldap_group_grant="mcp.wiki",
        log_args=lambda _: {},
    )
)
