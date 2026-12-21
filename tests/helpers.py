"""Import the add-on's pure modules without executing the NVDA entry point."""

from pathlib import Path
import sys
import types


ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "addon" / "globalPlugins" / "gitflicForNVDA"
PYSITE = ROOT / ".pysite"
if PYSITE.exists() and str(PYSITE) not in sys.path:
    sys.path.insert(0, str(PYSITE))

if "gitflicForNVDA" not in sys.modules:
    package = types.ModuleType("gitflicForNVDA")
    package.__path__ = [str(PLUGIN_DIR)]
    sys.modules["gitflicForNVDA"] = package


_MISSING = object()


class FakeResponse:
    def __init__(self, status=200, data=_MISSING, *, headers=None, content=None, raw_chunks=None):
        self.status_code = status
        self.headers = headers or {}
        self._data = data
        self._json_error = False
        self.closed = False
        if raw_chunks is not None:
            self._chunks = list(raw_chunks)
            self.content = b"".join(self._chunks)
        elif data is not _MISSING:
            import json

            self.content = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self._chunks = [self.content]
        else:
            self.content = content if content is not None else b""
            self._chunks = [self.content] if self.content else []

    def json(self):
        if self._data is _MISSING:
            raise ValueError("no JSON")
        return self._data

    def iter_content(self, chunk_size=1):
        for chunk in self._chunks:
            for index in range(0, len(chunk), chunk_size):
                yield chunk[index:index + chunk_size]

    def close(self):
        self.closed = True


class FakeRequester:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(method, url, **kwargs)
        return item
