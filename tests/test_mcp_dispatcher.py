from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from echomemo import mcp_server
from echomemo.config import load_config
from echomemo.daemon import DaemonUnavailable
from echomemo.modules import load_modules
from echomemo.writer import WriteError


@pytest.fixture
def role(role_config_path, tmp_path):
    config = load_config(role_config_path(tmp_path))
    return config, load_modules(config)


def test_offline_session_owns_one_watcher_and_stops_it_on_exit(role):
    with mcp_server.MCPDispatcher(*role, online=False) as dispatcher:
        assert dispatcher.daemon is None
        tool, arguments = "memory_manage", {"action": "list_modules"}
        first = dispatcher.call(tool, arguments)
        watcher = dispatcher._local._watcher
        assert watcher._thread.is_alive()
        assert dispatcher.call(tool, arguments) == first
        assert dispatcher._local._watcher is watcher
    assert not watcher._observer.is_alive() and not watcher._thread.is_alive()
    with pytest.raises(RuntimeError, match="closed"):
        dispatcher.call(tool, arguments)


def test_close_waits_for_inflight_offline_calls(role, monkeypatch):
    entered = [Event(), Event()]
    finish = [Event(), Event()]
    local = Mock()

    def invoke(tool, arguments):
        number = arguments["number"]
        entered[number].set()
        assert finish[number].wait(10)
        local.close.assert_not_called()
        return number

    local.invoke.side_effect = invoke
    factory = Mock(return_value=local)
    monkeypatch.setattr(mcp_server, "EchoMemoService", factory)
    dispatcher = mcp_server.MCPDispatcher(*role, online=False)
    with ThreadPoolExecutor(max_workers=3) as pool:
        calls = [pool.submit(dispatcher.call, "memory_write", {"number": i}) for i in range(2)]
        try:
            assert all(event.wait(10) for event in entered)
            close = pool.submit(dispatcher.__exit__)
            finish[0].set()
            assert calls[0].result(timeout=10) == 0
            assert not close.done()
        finally:
            for event in finish:
                event.set()
        assert calls[1].result(timeout=10) == 1
        close.result(timeout=10)
    factory.assert_called_once_with(*role, watch=True)
    local.close.assert_called_once()


def test_online_failure_never_creates_local_service_and_reconnects_only_explicitly(role, monkeypatch):
    with mcp_server.MCPDispatcher(*role, library_id="a" * 32) as dispatcher:
        call = Mock(side_effect=[DaemonUnavailable("stopped"), {"ok": True}])
        monkeypatch.setattr(dispatcher.daemon, "call", call)
        with pytest.raises(WriteError) as error:
            dispatcher.call("memory_write", {"mode": "create"})
        assert error.value.code == "daemon_unavailable"
        assert dispatcher._local is None and not role[0].data_dir.exists()
        assert call.call_count == 1
        assert dispatcher.call("memory_read", {"node_id": "a"}, meta={"threadId": "x", "ignored": 0}) == {"ok": True}
        call.assert_called_with("memory_read", {"node_id": "a"}, host_required=True, metadata={"threadId": "x"})


def test_closes_http_client_even_when_host_cleanup_fails(role, monkeypatch):
    with pytest.raises(OSError, match="daemon cleanup failed"), mcp_server.MCPDispatcher(
        *role, library_id="a" * 32
    ) as dispatcher:
        monkeypatch.setattr(dispatcher.daemon, "close_host", Mock(side_effect=OSError("daemon cleanup failed")))
    assert dispatcher.daemon.client.is_closed and dispatcher.daemon.writes.is_closed
