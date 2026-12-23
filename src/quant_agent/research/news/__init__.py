"""Government & financial news collection module (research category).

Entry point: ``python -m quant_agent.research.news`` — see ``__main__.py``.
Design records: ``docs/news/DEVLOG.md``; operations & scheduling:
``docs/news/OPERATIONS.md``. Contract per ``handover/RESEARCH_NEWS_AGENT.md``.
"""
from .config import NewsConfig, NewsConfigError, load_news_config

__all__ = ["NewsConfig", "NewsConfigError", "load_news_config"]
