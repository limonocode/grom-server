import pytest_asyncio
from mock_xai import MockRealtimeServer


@pytest_asyncio.fixture
async def mock_xai():
    server = MockRealtimeServer()
    await server.start()
    yield server
    await server.stop()
