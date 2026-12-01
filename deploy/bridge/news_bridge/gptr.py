from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx


class GptrError(RuntimeError):
    pass


def build_task_prompt(
    *,
    topic_name: str,
    dimensions: list[str],
    instructions: str,
    sources: list[dict[str, Any]],
    generated_at: datetime,
    timezone: str,
    lookback_hours: int,
) -> str:
    dimension_text = "、".join(dimensions) if dimensions else "综合要闻"
    source_lines = []
    for source in sources[:24]:
        published = source.get("published_at") or "时间未知"
        source_lines.append(
            f"- [{source['source_id']}] {source['title']} | {source['domain']} | {published}"
        )
    source_list = "\n".join(source_lines)
    local_time = generated_at.astimezone(ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M")
    return f"""你是一名严谨的中文财经/国际新闻编辑。请基于检索到的证据，为「{topic_name}」撰写一份可直接推送到群聊的新闻简报。

时间：{local_time}（{timezone}）
覆盖窗口：最近 {lookback_hours} 小时
必须覆盖的维度：{dimension_text}
额外要求：{instructions or "无"}

写作规则（必须遵守）：
1. 只能使用检索结果中的证据，不得使用记忆、常识补全或编造事实。
2. 每一个包含事实、数字、日期、引述或判断的句子，句末必须标注来源，格式为 [S01]、[S02]。
3. 只能引用下方列出的 source_id；不要自造 S 编号。
4. 数字、百分比、日期、价格、涨跌幅必须与来源原文一致；无法确认时写“未披露”，不要猜测。
5. 同一结论尽量引用两个以上独立域名；只有一个来源时，在该句后写“（单一来源）”。
6. 如果某个维度没有足够新信息，明确写“本期无重要更新”，不要用旧闻填充。
7. 区分“事实”与“机构观点/市场预期”，不要把预期写成已发生事实。
8. 输出 Markdown，结构为：一句话结论、分维度要点、市场影响或后续观察、需要继续跟踪的风险。
9. 不要输出“作为AI”“根据我的知识”等套话；不要写参考文献列表，桥接层会自动追加来源。

可用证据索引：
{source_list}
"""


def _extract_report(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise GptrError("GPT-Researcher returned non-object JSON")
    report = payload.get("report")
    if isinstance(report, str) and report.strip():
        return report.strip()
    message = payload.get("message") or payload.get("detail") or payload
    raise GptrError(f"GPT-Researcher returned no report: {message}")


async def generate_report(
    client: httpx.AsyncClient,
    base_url: str,
    task: str,
    *,
    timeout_seconds: int = 420,
) -> str:
    payload = {
        "task": task,
        "report_type": "research_report",
        "report_source": "web",
        "tone": "Objective",
        "source_urls": [],
        "query_domains": [],
        "generate_in_background": False,
        "repo_name": "",
        "branch_name": "",
    }
    try:
        response = await client.post(
            f"{base_url}/report/",
            json=payload,
            timeout=httpx.Timeout(timeout_seconds, connect=15),
        )
        response.raise_for_status()
        body = response.json()
    except httpx.TimeoutException as exc:
        raise GptrError(f"GPT-Researcher timed out after {timeout_seconds}s") from exc
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:500]
        raise GptrError(f"GPT-Researcher HTTP {exc.response.status_code}: {detail}") from exc
    except httpx.HTTPError as exc:
        raise GptrError(f"GPT-Researcher request failed: {exc}") from exc
    except ValueError as exc:
        raise GptrError("GPT-Researcher returned non-JSON") from exc
    return _extract_report(body)
