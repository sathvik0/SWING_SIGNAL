import pytest

from backend.core.db import make_engine, upgrade_db
from backend.data.store import PriceStore


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    upgrade_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def store(engine):
    return PriceStore(engine)
