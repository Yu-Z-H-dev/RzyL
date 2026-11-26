import logging
import time
from collections import defaultdict
from pathlib import Path

from nonebot import require
from nonebot.adapters import Event
from nonebot.rule import Rule

from .ai_match import ai_match
from .config import ALLOWED_GROUPS, KEYWORDS, QQ_ALLOWED_GROUPS, get_image_path

logger = logging.getLogger(__name__)

require("nonebot_plugin_alconna")
require("src.plugins.easter_egg")

from src.plugins.easter_egg import try_load_random_text
from src.utils.adapter_compat import compose_image_reply, is_qq_event
from src.utils.ai_error import format_ai_error
from src.utils.safe_send import safe_finish, safe_send

from nonebot_plugin_alconna import (
    Alconna,
    Args,
    Match,
    on_alconna,
)

RATE_LIMIT = defaultdict(list)
MAX_REQUESTS_PER_MINUTE = 10


def check_rate_limit(user_id: str) -> bool:
    now = time.time()
    user_requests = RATE_LIMIT[user_id]
    user_requests = [t for t in user_requests if now - t < 60]
    RATE_LIMIT[user_id] = user_requests
    return len(user_requests) < MAX_REQUESTS_PER_MINUTE


def validate_input(text: str) -> bool:
    if not text or not text.strip():
        return False
    if len(text) > 100:
        return False
    return True


def check_group(event: Event) -> bool:
    # QQ 官方机器人的群标识是 group_openid（字符串），与 OneBot 的数字群号是两套体系
    if is_qq_event(event):
        group_openid = getattr(event, "group_openid", None)
        if group_openid is None:  # C2C 私聊
            return True
        return not QQ_ALLOWED_GROUPS or group_openid in QQ_ALLOWED_GROUPS

    group_id = getattr(event, "group_id", None)
    if group_id is None:
        return True
    if not ALLOWED_GROUPS:
        return True
    return group_id in ALLOWED_GROUPS


dawu2 = on_alconna(
    Alconna("大雾2", Args["name", str]),
    rule=Rule(check_group),
    priority=0,
    block=True,
)


def find_keywords(text: str) -> list[str]:
    """在输入里找命中的关键词，避免「具体实验名顺带带出同系列另一个」。

    匹配分两级：
    1. **精确命中**优先：若有别名与输入完全相等，只返回这些键
       （「对切透镜」这个别名两个实验都登记了，所以只输入它时两个都返回）；
    2. 只有子串命中时，每个键取它命中的**最长**别名；若某键的命中别名是另一个键
       命中别名的**真子串**，说明它只是被更具体的名字顺带匹配到，丢弃
       （输入「对切透镜2」时，1 号仅命中「对切透镜」，是「对切透镜2」的真子串 → 丢弃）。
    """
    text = text.strip()
    if not text:
        return []

    exact_keywords = [
        keyword
        for keyword, aliases in KEYWORDS.items()
        if any(alias and alias == text for alias in aliases)
    ]
    if exact_keywords:
        return exact_keywords

    matched: list[tuple[str, str]] = []  # (关键词, 命中的最长别名)
    for keyword, aliases in KEYWORDS.items():
        best_alias = ""
        for alias in aliases:
            if alias and alias in text and len(alias) > len(best_alias):
                best_alias = alias
        if best_alias:
            matched.append((keyword, best_alias))

    found_keywords: list[str] = []
    for keyword, alias in matched:
        shadowed = any(
            alias != other_alias and alias in other_alias
            for other_keyword, other_alias in matched
            if other_keyword != keyword
        )
        if not shadowed:
            found_keywords.append(keyword)
    return found_keywords


async def send_keyword_images(
    event: Event,
    keywords: list[str],
    prefix: str = "",
):
    items: list[tuple[str, Path]] = []
    missing_keywords: list[str] = []
    for keyword in keywords:
        if keyword not in KEYWORDS:
            continue
        image_path = get_image_path(keyword)
        if image_path.exists():
            first_alias = KEYWORDS[keyword][0] if KEYWORDS[keyword] else keyword
            items.append((first_alias, image_path))
        else:
            missing_keywords.append(keyword)

    if not items:
        await safe_finish(
            dawu2,
            f"{prefix}: {', '.join(keywords)}，但所有图片文件都不存在",
        )
        return

    footer = ""
    if missing_keywords:
        footer += f"\n部分图片文件不存在: {', '.join(missing_keywords)}"
    if random_text := try_load_random_text():
        footer += f"\n{random_text}"

    message = compose_image_reply(
        event,
        images=items,
        header=prefix,
        footer=footer,
    )
    await safe_finish(dawu2, message)


@dawu2.handle()
async def _(
    event: Event,
    name: Match[str]
):
    logger.info(f"收到请求: 群{getattr(event, 'group_id', getattr(event, 'group_openid', '私聊'))}, 用户{event.get_user_id()}, 内容{name.result}")

    if not name.available:
        return

    if not validate_input(name.result):
        await safe_finish(dawu2, "输入无效，请提供有效的实验名称（1-100个字符）")
        return

    if not check_rate_limit(event.get_user_id()):
        await safe_finish(dawu2, "请求过于频繁，请稍后再试（每分钟最多10次请求）")
        return

    if name.result == "ls":
        output_lines = []
        for keyword, aliases in KEYWORDS.items():
            output_lines.append(", ".join(aliases))
        await safe_finish(dawu2, "\n".join(output_lines))
    elif name.result == "help":
        await safe_finish(dawu2,
            "使用方法: 大雾2 实验名称\n例如: 大雾2 霍尔效应\n\n这是二级大雾（物理实验考试题库）查询，返回对应实验的预习测与出门测题目图片。\n如果有多个关键词匹配，会显示所有匹配的关键词和对应的图片。\n如果有关键词匹配但图片不存在，会显示缺失的图片文件名。\n如果没有匹配的关键词，会提示没有找到关键词。",
            reply_message=True,
        )
    else:
        found_keywords = find_keywords(name.result)
        if found_keywords:
            await send_keyword_images(event, found_keywords)
        else:
            await safe_send(dawu2,
                f"正在尝试AI匹配...",
                reply_message=True,
            )
            ai_keywords, error = await ai_match(name.result, KEYWORDS)

            if error:
                # 失败原因可区分：config / timeout / network / http_<状态码> / parse / unknown
                await safe_finish(dawu2, format_ai_error(error), reply_message=True)
            elif ai_keywords:
                await send_keyword_images(event, ai_keywords, "AI匹配到： ")
            else:
                await safe_finish(dawu2,
                    f"AI也没有找到匹配的关键词，使用'大雾2 ls'查看关键词列表",
                    reply_message=True,
                )
