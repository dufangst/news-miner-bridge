from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable


CITATION_RE = re.compile(r"\[(S\d{2,3})\]|【(S\d{2,3})】")
URL_RE = re.compile(r"https?://[^\s)\]>]+")
DATE_RE = re.compile(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b")
SIGNIFICANT_NUMBER_RE = re.compile(
    r"(?<![\w.])((?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\s*(?:%|％|个百分点|基点|bp|亿美元|亿港元|亿|万|点|美元|港元|元))?)"
)
QUOTE_RE = re.compile(r"[“\"「『]([^”\"」』]{4,300})[”\"」』]")


@dataclass(frozen=True)
class Source:
    source_id: str
    url: str
    title: str
    domain: str
    published_at: str | None
    text: str


def _citation_id(match: re.Match[str]) -> str:
    return match.group(1) or match.group(2)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.replace(",", "").replace("，", "")
    text = re.sub(r"[\s\u3000]+", "", text)
    text = text.replace("“", '"').replace("”", '"').replace("「", '"').replace("」", '"')
    text = text.replace("‘", "'").replace("’", "'")
    return text


def _source_map(sources: Iterable[dict[str, Any]]) -> dict[str, Source]:
    mapped: dict[str, Source] = {}
    for item in sources:
        mapped[item["source_id"]] = Source(
            source_id=item["source_id"],
            url=item.get("url", ""),
            title=item.get("title", ""),
            domain=item.get("domain", ""),
            published_at=item.get("published_at"),
            text=item.get("text", ""),
        )
    return mapped


def _line_citations(line: str) -> list[str]:
    return [_citation_id(match) for match in CITATION_RE.finditer(line)]


def _quoted_segments(quote: str) -> list[str]:
    parts = re.split(r"…+|\.{3,}", quote)
    return [part.strip() for part in parts if len(part.strip()) >= 4]


def _number_variants(raw: str) -> set[str]:
    compact = raw.replace(" ", "")
    variants = {compact, compact.replace(",", ""), compact.replace("％", "%")}
    digits = re.sub(r"[^\d.]", "", compact)
    if digits:
        variants.add(digits)
        try:
            value = float(digits)
            if value.is_integer():
                variants.add(f"{int(value):,}")
        except ValueError:
            pass
    return {variant for variant in variants if variant}


def _is_significant_number(raw: str) -> bool:
    compact = raw.replace(" ", "")
    if any(unit in compact for unit in ("%", "％", "亿", "万", "点", "美元", "港元", "元", "bp", "基点", "个百分点")):
        return True
    digits = re.sub(r"[^\d.]", "", compact)
    if not digits:
        return False
    try:
        value = float(digits)
    except ValueError:
        return False
    if "." in digits:
        return True
    if "," in compact:
        return True
    return value >= 1000


def verify_report(
    markdown: str,
    sources: Iterable[dict[str, Any]],
    *,
    dimensions: list[dict[str, Any]] | None = None,
    min_independent_domains: int = 2,
) -> dict[str, Any]:
    source_map = _source_map(sources)
    citation_ids: list[str] = []
    missing_citations: list[str] = []
    for match in CITATION_RE.finditer(markdown):
        source_id = _citation_id(match)
        citation_ids.append(source_id)
        if source_id not in source_map and source_id not in missing_citations:
            missing_citations.append(source_id)

    quote_results: list[dict[str, Any]] = []
    for match in QUOTE_RE.finditer(markdown):
        quote = match.group(1).strip()
        tail = markdown[match.end() : match.end() + 80]
        citation = CITATION_RE.search(tail)
        source_id = _citation_id(citation) if citation else None
        if source_id and source_id in source_map:
            haystack = _normalize(source_map[source_id].text)
            segments = _quoted_segments(quote)
            matched = bool(segments) and all(_normalize(segment) in haystack for segment in segments)
            quote_results.append(
                {"source_id": source_id, "quote": quote, "matched": matched}
            )
        elif source_id:
            quote_results.append({"source_id": source_id, "quote": quote, "matched": False})

    body_for_numbers = URL_RE.sub(" ", markdown)
    body_for_numbers = DATE_RE.sub(" ", body_for_numbers)
    body_for_numbers = CITATION_RE.sub(" ", body_for_numbers)
    number_results: list[dict[str, Any]] = []
    seen_numbers: set[str] = set()
    all_source_text = _normalize(" ".join(source.text for source in source_map.values()))
    for match in SIGNIFICANT_NUMBER_RE.finditer(body_for_numbers):
        raw = match.group(1).strip()
        if raw in seen_numbers or not _is_significant_number(raw):
            continue
        seen_numbers.add(raw)
        matched = any(_normalize(variant) in all_source_text for variant in _number_variants(raw))
        number_results.append({"number": raw, "matched": matched})

    cited_sources = []
    seen_sources: set[str] = set()
    for source_id in citation_ids:
        if source_id in seen_sources or source_id not in source_map:
            continue
        seen_sources.add(source_id)
        cited_sources.append(source_map[source_id])
    domains = sorted({source.domain for source in cited_sources if source.domain})

    single_source_lines: list[dict[str, str]] = []
    for line in markdown.splitlines():
        ids = _line_citations(line)
        if not ids:
            continue
        line_domains = {source_map[sid].domain for sid in ids if sid in source_map and source_map[sid].domain}
        if len(line_domains) == 1 and SIGNIFICANT_NUMBER_RE.search(line):
            single_source_lines.append(
                {"line": line.strip()[:240], "domain": next(iter(line_domains))}
            )

    coverage: dict[str, int] = {}
    for dimension in dimensions or []:
        name = str(dimension.get("name", "")).strip()
        keywords = [str(keyword).lower() for keyword in dimension.get("keywords", [])]
        if not name:
            continue
        count = 0
        for source in source_map.values():
            text = source.text.lower()
            if any(keyword and keyword in text for keyword in keywords):
                count += 1
        coverage[name] = count

    quote_total = len(quote_results)
    quote_matched = sum(1 for item in quote_results if item["matched"])
    number_total = len(number_results)
    number_matched = sum(1 for item in number_results if item["matched"])
    valid_citations = len(citation_ids) - len(missing_citations)
    ok = (
        bool(citation_ids)
        and not missing_citations
        and quote_total == quote_matched
        and number_total == number_matched
        and len(domains) >= min_independent_domains
    )
    warnings: list[str] = []
    if not citation_ids:
        warnings.append("报告没有 [Sxx] 来源标注")
    if missing_citations:
        warnings.append(f"引用了不存在的来源：{', '.join(missing_citations)}")
    if quote_total != quote_matched:
        warnings.append(f"{quote_total - quote_matched} 处引文未能在原文中匹配")
    if number_total != number_matched:
        warnings.append(f"{number_total - number_matched} 个显著数字未能在来源中匹配")
    if len(domains) < min_independent_domains:
        warnings.append(f"独立来源域名只有 {len(domains)} 个，低于要求 {min_independent_domains}")
    if single_source_lines:
        warnings.append(f"{len(single_source_lines)} 处含数字的结论只有一个来源域名")

    return {
        "ok": ok,
        "citations": {
            "total": len(citation_ids),
            "valid": valid_citations,
            "missing": missing_citations,
        },
        "quotes": {"total": quote_total, "matched": quote_matched, "items": quote_results},
        "numbers": {"total": number_total, "matched": number_matched, "items": number_results},
        "domains": domains,
        "independent_domains": len(domains),
        "single_source_lines": single_source_lines,
        "coverage": coverage,
        "warnings": warnings,
    }


def _format_source_line(source: Source) -> str:
    published = source.published_at[:10] if source.published_at else "时间未知"
    return f"- [{source.source_id}] [{source.title}]({source.url}) — {source.domain} · {published}"


def render_verified_markdown(
    markdown: str,
    sources: Iterable[dict[str, Any]],
    verification: dict[str, Any],
    *,
    topic_name: str,
    generated_at: str,
    min_independent_domains: int,
) -> str:
    source_map = _source_map(sources)
    citation_ids = []
    for match in CITATION_RE.finditer(markdown):
        source_id = _citation_id(match)
        if source_id in source_map and source_id not in citation_ids:
            citation_ids.append(source_id)
    if not citation_ids:
        citation_ids = [source.source_id for source in list(source_map.values())[:5]]

    lines = [markdown.strip(), "", "---", "", "### 自动核验"]
    citations = verification["citations"]
    quotes = verification["quotes"]
    numbers = verification["numbers"]
    lines.append(f"- 引文可追溯：{citations['valid']}/{citations['total']}")
    lines.append(f"- 引文原文匹配：{quotes['matched']}/{quotes['total']}")
    lines.append(f"- 显著数字匹配：{numbers['matched']}/{numbers['total']}")
    lines.append(f"- 独立来源域名：{verification['independent_domains']}（要求 ≥ {min_independent_domains}）")
    if verification["ok"]:
        lines.append("- 结论：自动核验通过；仍建议对关键交易决策人工复核。")
    else:
        lines.append("- 结论：自动核验有告警，请结合下方提示阅读。")

    if verification["coverage"]:
        lines.extend(["", "### 覆盖检查"])
        for name, count in verification["coverage"].items():
            if count:
                lines.append(f"- {name}：{count} 篇相关来源")
            else:
                lines.append(f"- {name}：本期无重要更新")

    if verification["single_source_lines"]:
        lines.extend(["", "### 单一来源提示"])
        for item in verification["single_source_lines"][:8]:
            lines.append(f"- {item['line']}（仅 {item['domain']}）")

    if verification["warnings"]:
        lines.extend(["", "### 核验告警"])
        for warning in verification["warnings"]:
            lines.append(f"- {warning}")

    lines.extend(["", "### 证据来源"])
    for source_id in citation_ids:
        lines.append(_format_source_line(source_map[source_id]))

    lines.extend(
        [
            "",
            f"> 生成时间：{generated_at} · 主题：{topic_name}",
            "> 说明：自动核验只能确认引文和显著数字能在本次抓取的原文中找到，不能替代人工事实核查；付费墙、反爬、页面改版和实时行情可能造成遗漏。",
        ]
    )
    return "\n".join(lines).strip() + "\n"


def fallback_brief(topic_name: str, sources: Iterable[dict[str, Any]], error: str) -> str:
    items = list(sources)[:8]
    lines = [
        f"# {topic_name} 简报（降级版）",
        "",
        f"> GPT-Researcher 本次调用失败：{error}",
        "> 以下仅列出来源标题和链接，不做模型归纳，避免在缺少核验的情况下生成结论。",
        "",
        "## 本次抓取到的来源",
    ]
    for source in items:
        published = source.get("published_at") or "时间未知"
        lines.append(f"- [{source['source_id']}] [{source['title']}]({source['url']}) — {source['domain']} · {published}")
    lines.extend(
        [
            "",
            "## 处理建议",
            "- 检查 GPT-Researcher 容器日志与 `OPENAI_BASE_URL` 是否指向 DeepSeek 兼容端点。",
            "- 若错误是 “LLM returned empty response”，通常是推理模型把 `max_tokens` 预算耗在思考过程；调大 `SMART_TOKEN_LIMIT`。",
            "- 修复后可在桥接服务上手动重跑该主题。",
        ]
    )
    return "\n".join(lines)
