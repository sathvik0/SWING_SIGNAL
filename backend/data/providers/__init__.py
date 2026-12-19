from backend.core.config import AppConfig
from backend.data.providers.base import DataProvider, FetchResult
from backend.data.providers.csv_local import CSVLocalProvider
from backend.data.providers.yfinance_provider import YFinanceProvider

__all__ = ["DataProvider", "FetchResult", "CSVLocalProvider", "YFinanceProvider", "make_provider"]


def make_provider(cfg: AppConfig) -> DataProvider:
    name = cfg.data.provider
    if name == "yfinance":
        return YFinanceProvider(
            requests_per_second=cfg.data.requests_per_second,
            batch_size=cfg.data.batch_size,
            max_retries=cfg.data.max_retries,
        )
    if name == "csv_local":
        return CSVLocalProvider(cfg.path(cfg.data.csv_dir))
    raise ValueError(f"unknown data provider {name!r} (kite/upstox are not implemented yet)")
