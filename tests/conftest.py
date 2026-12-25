import pytest

from xwa_drydock import websites


@pytest.fixture(autouse=True)
def opened(monkeypatch):
    """The addresses that would open in the browser. No test opens a real one."""
    urls = []
    websites._visited.clear()
    monkeypatch.setattr(websites, "_launch", lambda url: urls.append(url) or True)
    return urls
