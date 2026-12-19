# API Reference — chinese-scraper-utils v0.3.1

> 版本说明：PyPI 当前发布版本为 0.3.0（2026-12-20 查询）；本文件对应仓库源码版本 0.3.1，尚未发布到 PyPI。

## Core Utilities

### `parse_date(s: str) -> str`
解析结构化日期字符串，返回 `YYYY-MM-DD` 格式。无法解析返回 `""`。

| Input | Output |
|-------|--------|
| `"2026-05-04"` | `"2026-05-04"` |
| `"2026/05/04"` | `"2026-05-04"` |
| `"2026.05.04"` | `"2026-05-04"` |
| `"20260504"` | `"2026-05-04"` |
| `"2026-05-04 14:30:00"` | `"2026-05-04"` |
| `"北京国家会议中心"` | `""` |

### `try_parse_date(s: str) -> str | None`
同 `parse_date()`，但无法解析时返回 `None`。

### `extract_date(text: str) -> str`
从中文自由文本提取日期。

```python
extract_date("2026年5月4日上海有漫展") # "2026-05-04"
extract_date("2026年5月4日-6日")     # "2026-05-04"
```

仅写月日时，如果该日期比当前日期早超过 90 天，会推断为下一年。
例如在 2026-12-20 调用 `extract_date("5月4日上海有漫展")` 得到 `"2027-05-04"`。

### `extract_city(text: str, extra_cities=None) -> str`
从文本提取城市名。假后缀（路/街/道/村/区...）后的匹配会被忽略。

```python
extract_city("活动在上海举办")         # "上海"
extract_city("西安路有个活动")         # ""  (假后缀保护)
extract_city("日喀则有活动", extra_cities=["日喀则"])  # "日喀则"
```

### `normalize_city(city: str) -> str`
规范化城市名：去空格、去"市"后缀、"中国"/"全国"→空。

### `CITIES: list[str]`
50 个主要中国城市列表。

### `guess_category(title: str) -> str`
根据标题猜测活动类别。使用最长匹配优先。返回 `"漫展"|"同人展"|"演唱会"|"音乐会"|"舞台剧"|"展览"|"其他"`。

### `stable_id(*parts: str) -> str`
确定性的 SHA256 短 ID（16 hex chars），跨进程重启不变。

### `random_ua() -> str`
随机返回 20 条 User-Agent 中的一条。

### `UA_POOL: list[str]`
20 条 User-Agent 池（Chrome/Firefox/Edge/Safari，桌面+移动）。

---

## Web Search

### `SearchResult`
```python
@dataclass
class SearchResult:
    title: str      # 网页标题
    url: str        # 网页链接
    snippet: str    # 内容摘要
```

### `search_web(query: str, max_results: int = 10) -> list[SearchResult]`
DuckDuckGo 搜索。需要 `pip install chinese-scraper-utils[search]`。
ddgs 未安装或搜索失败时返回空列表。

---

## Hot Topic Scrapers

### `HotTopic`
```python
@dataclass
class HotTopic:
    title: str      # 话题标题
    summary: str    # 热度描述
    url: str        # 链接
    source: str     # "微博热搜" | "知乎热榜" | "Hacker News"
    raw_score: int  # 原始热度数值
```

### `scrape_weibo_hot() -> list[HotTopic]`
抓取微博实时热搜榜。

### `scrape_zhihu_hot() -> list[HotTopic]`
抓取知乎热榜。

### `scrape_hackernews_top() -> list[HotTopic]`
抓取 Hacker News 首页热门（30 条，并发获取详情）。

---

## LLM Extraction Pipeline

The extraction pipeline is optional. Core scraping utilities do not require an
LLM SDK; install `chinese-scraper-utils[llm]` only when using `DeepSeekClient`.

### `ExtractedEvent`
```python
@dataclass
class ExtractedEvent:
    title: str
    date: str
    end_date: str | None
    city: str
    venue: str
    category: str
    confidence: float       # 0.0-1.0，规则计算
    source_text: str        # 溯源：提取自哪段原文
    source_index: int       # 溯源：对应 texts 索引
```

### `EventExtractor`
```python
class EventExtractor:
    def __init__(
        self,
        client: LLMClient,
        event_types: list[str],          # ["漫展", "同人展", "演唱会", ...]
        min_confidence: float = 0.5,
        temperature: float = 0.1,
        extra_cities: list[str] | None = None,
        cache_path: str | None = None,   # 缓存文件路径
        cache_ttl_days: int = 7,
        progress_callback: Callable[[str, int, int], None] | None = None,
        # progress_callback(阶段说明, 当前步骤 1-5, 总步骤 5)
    )

    def extract(
        self,
        texts: list[str],
        *,
        custom_prompt: str | None = None,
        min_score: int = 3,
    ) -> list[ExtractedEvent]

    def dry_run(
        self,
        texts: list[str],
        *,
        min_score: int = 3,
    ) -> list[dict]  # 不调 API 的预检
```

`custom_prompt` 在当前版本中不会写入提示词；传入非 `None` 值时，提示词中的活动类型列表会变为空，而后续校验仍按 `event_types` 过滤。当前版本建议保持 `custom_prompt=None`，通过 `event_types` 指定活动类型。

五阶段管道：
1. **Prefilter** — 噪音过滤 + 关键词打分（日期+2/城市+1/场馆+1/活动词+1）
2. **Domain Filter** — 只提取 event_types 范围内的活动
3. **LLM Extract** — the configured `LLMClient` (DeepSeek JSON mode by default) + temperature=0.1
4. **Validate & Score** — 规则计算 confidence（date+0.3/city+0.25/venue+0.15/category+0.15/title+0.15）
5. **Dedup** — 指纹哈希 → 模糊匹配 → 高置信覆盖

### `extract_events(texts, client, *, event_types, ...) -> list[ExtractedEvent]`
便捷函数，等价于 `EventExtractor(...).extract(texts)`。

---

## LLM Client

### `DeepSeekClient` (optional)
```python
class DeepSeekClient:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-v4-flash",
        max_retries: int = 3,
        thinking: bool = False,
    )

    # 同步
    def chat(self, messages, temperature=0.3, max_tokens=8192) -> str
    def chat_json(self, messages, temperature=0.3, max_tokens=8192) -> dict | list

    # 异步
    async def achat(self, messages, temperature=0.3, max_tokens=8192) -> str
    async def achat_json(self, messages, temperature=0.3, max_tokens=8192) -> dict | list

    # 用量跟踪
    last_usage: dict[str, int] | None   # 最近一次 token 用量
    total_cost: float                   # 累计 USD 费用
```
内置 429/500/502/503/504 重试（指数退避 + jitter）、熔断器保护。`chat_json` 解析失败时自动回退重试（不加 JSON mode）。

---

## Rate Limiter

### `RateLimiter`
```python
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

class RateLimiter:
    def __init__(self, min_interval: float = 2.0)
    # min_interval < 0 时抛 ValueError

    async def wait(self) -> None
    # 等待至可发起请求；首次调用不等待

    async def fetch_with_retry(
        self,
        fetch_fn: Callable[[], Awaitable[T]],
        max_retries: int = 3,
    ) -> T
    # max_retries 是总尝试次数，必须 >= 1

    def limit(self, func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]
    # 装饰器，仅施加最小间隔，不做重试
```

重试范围限定为 HTTP 429/500/502/503/504 和瞬时传输错误
（`httpx.TransportError`、内置 `ConnectionError`/`TimeoutError`）。
`Retry-After` 支持秒数与 HTTP-date，等待上限 60 秒；缺省时使用带抖动的
指数退避。重试耗尽后，429 抛 `RateLimitError(retry_after=...)`；5xx 和
`httpx` 传输异常抛 `NetworkError(url=...)`。内置 `ConnectionError`/`TimeoutError`
也参与重试，耗尽后按原类型抛出。404 等不可重试响应原样返回；
`ValueError` 等非瞬态异常不重试，立即向上抛出。

---

## Error Types

```python
ScraperError          # 基类
├── RateLimitError    # HTTP 429 / 平台限流
├── ExtractionError   # LLM 提取失败
├── ValidationError   # 数据校验失败
├── NetworkError      # 网络超时/DNS/连接错误
└── CircuitBreakerOpen  # 熔断器已打开 (v0.3.0)
```

所有异常类均可从包根导入，包括 `ValidationError`。

---

## Scraper Registry

### `register_scraper(name: str)`
装饰器：将热点抓取函数注册到全局注册表。

### `list_scrapers() -> list[str]`
返回所有已注册的热点抓取器名称。

### `scrape_all() -> dict[str, list[HotTopic]]`
运行所有已注册的抓取器，返回 `{名称: 结果列表}`。

```python
from chinese_scraper_utils import register_scraper, scrape_all

@register_scraper("my_source")
def scrape_my_source() -> list[HotTopic]:
    ...

all_results = scrape_all()  # {"weibo": [...], "zhihu": [...], ...}
```

---

## LLM Client Protocol

### `LLMClient`
Protocol 类，定义 `EventExtractor` 接受的 LLM 客户端接口：

```python
from typing import Protocol, runtime_checkable

@runtime_checkable
class LLMClient(Protocol):
    model: str
    def chat(self, messages, *, temperature=0.3, max_tokens=8192) -> str: ...
    def chat_json(self, messages, *, temperature=0.3, max_tokens=8192) -> dict | list: ...
```

`DeepSeekClient` 已满足此协议。第三方 provider 只需实现 `chat`/`chat_json` 即可接入 `EventExtractor`。

核心工具（日期、城市、UA、抓取和搜索）不需要安装 `openai`；只有使用
`DeepSeekClient` 时才需要 `pip install chinese-scraper-utils[llm]`。

---

## CLI

```bash
# 搜索
python -m chinese_scraper_utils search "五一北京漫展" -n 5

# 抓取热点
python -m chinese_scraper_utils scrape-weibo
python -m chinese_scraper_utils scrape-zhihu
python -m chinese_scraper_utils scrape-hn

# LLM 提取 （需要 DEEPSEEK_API_KEY）
python -m chinese_scraper_utils extract posts.json -t "漫展,演唱会" -c 0.5 -v
```

`extract` 的输入是文件路径（UTF-8）。文件不存在或无法读取时，命令向 stderr
输出错误并以状态码 1 退出；输入内容先按 JSON 解析，失败后按非空行处理。
