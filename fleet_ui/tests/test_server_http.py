"""HTTPレイヤー(CSRFヘッダ・Hostヘッダ)の検証。

最終レビューで、CSRF対策(X-Fleet-UIヘッダ)にHTTP層のテストが一切無いことが
指摘された。「セキュリティ機構はテストが無ければ、次のリファクタで
静かに消える」ため、ここではソケット越しに本物のリクエストを送り、実際に
ガードが効くことを確認する。remove_child / remove_preview は差し替えて、実名簿・
実ネットワーク/SSHには一切触れない(稼働中の実機・fleet-ui.serviceには触れない)。
"""
import http.client
import json
import threading

import fleet_ui.server as server_mod


def _start_server(monkeypatch, remove_fn):
    monkeypatch.setattr(server_mod, "remove_child", remove_fn)
    srv = server_mod.make_server(host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def _post(port, headers, body, path="/api/remove"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", path, body=json.dumps(body), headers=headers)
        r = conn.getresponse()
        return r.status, json.loads(r.read())
    finally:
        conn.close()


def test_post_without_csrf_header_is_rejected(monkeypatch):
    calls = []
    srv, port = _start_server(
        monkeypatch, lambda req: (calls.append(req), {"ok": True, "message": ""})[1]
    )
    try:
        status, body = _post(port, {"Content-Type": "application/json"}, {"entry": "zero2"})
        assert status == 403
        assert body["ok"] is False
        assert calls == []  # remove_child は一切呼ばれない
    finally:
        srv.shutdown()


def test_post_with_csrf_header_is_dispatched(monkeypatch):
    calls = []
    srv, port = _start_server(
        monkeypatch,
        lambda req: (calls.append(req), {"ok": True, "message": "done"})[1],
    )
    try:
        status, body = _post(
            port,
            {"Content-Type": "application/json", "X-Fleet-UI": "1"},
            {"entry": "zero2", "device_id": "pizero2w"},
        )
        assert status == 200
        assert body == {"ok": True, "message": "done"}
        assert calls == [{"entry": "zero2", "device_id": "pizero2w"}]
    finally:
        srv.shutdown()


def test_post_with_wrong_host_header_is_rejected_even_with_csrf(monkeypatch):
    """DNS rebinding対策。Host が期待値でなければCSRFヘッダがあっても拒否する。"""
    calls = []
    srv, port = _start_server(monkeypatch, lambda req: (calls.append(req), {"ok": True})[1])
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.putrequest("POST", "/api/remove", skip_host=True)
        conn.putheader("Host", "evil.com")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("X-Fleet-UI", "1")
        body = json.dumps({"entry": "zero2"}).encode()
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        conn.send(body)
        r = conn.getresponse()
        assert r.status == 403
        r.read()
        conn.close()
        assert calls == []
    finally:
        srv.shutdown()


def test_get_with_wrong_host_header_is_also_rejected(monkeypatch):
    """GET(index.html / /api/fleet)もHostヘッダのガード対象。"""
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.putrequest("GET", "/", skip_host=True)
        conn.putheader("Host", "evil.com")
        conn.endheaders()
        r = conn.getresponse()
        assert r.status == 403
        r.read()
        conn.close()
    finally:
        srv.shutdown()


def test_remove_preview_without_csrf_header_is_rejected(monkeypatch):
    calls = []
    monkeypatch.setattr(server_mod, "remove_preview", lambda req: calls.append(req) or {})
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        status, body = _post(port, {"Content-Type": "application/json"},
                             {"entry": "zero2"}, path="/api/remove/preview")
        assert status == 403
        assert body["ok"] is False
        assert calls == []
    finally:
        srv.shutdown()


def test_remove_preview_with_wrong_host_is_rejected(monkeypatch):
    calls = []
    monkeypatch.setattr(server_mod, "remove_preview", lambda req: calls.append(req) or {})
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.putrequest("POST", "/api/remove/preview", skip_host=True)
        conn.putheader("Host", "evil.com")
        conn.putheader("X-Fleet-UI", "1")
        body = json.dumps({"entry": "zero2"}).encode()
        conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        conn.send(body)
        r = conn.getresponse()
        assert r.status == 403
        r.read()
        conn.close()
        assert calls == []
    finally:
        srv.shutdown()


def test_remove_preview_with_csrf_header_is_dispatched(monkeypatch):
    monkeypatch.setattr(server_mod, "remove_preview",
                        lambda req: {"ok": True, "entry": req["entry"]})
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        status, body = _post(
            port, {"Content-Type": "application/json", "X-Fleet-UI": "1"},
            {"entry": "zero2"}, path="/api/remove/preview")
        assert status == 200
        assert body == {"ok": True, "entry": "zero2"}
    finally:
        srv.shutdown()


def test_non_object_json_body_is_rejected(monkeypatch):
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        status, body = _post(
            port, {"Content-Type": "application/json", "X-Fleet-UI": "1"},
            ["zero2"], path="/api/remove")
        assert status == 400
        assert body["ok"] is False
    finally:
        srv.shutdown()


def test_addition_endpoints_no_longer_exist(monkeypatch):
    """追加は「子をこのハブへ付ける」だけ。CSRF ヘッダ付きでも 404。"""
    calls = []
    srv, port = _start_server(monkeypatch, lambda req: calls.append(req) or {"ok": True})
    try:
        for path in ("/api/step", "/api/adopt", "/api/migrate/list", "/api/migrate/take"):
            status, body = _post(
                port, {"Content-Type": "application/json", "X-Fleet-UI": "1"},
                {"step": "stop", "ip": "10.42.0.9", "old_host": "x", "entry": "zero2"},
                path=path)
            assert status == 404, path
            assert body["ok"] is False
        assert calls == []
    finally:
        srv.shutdown()


def test_get_fleet_has_no_registration_or_psk_keys(tmp_path, monkeypatch):
    inv = tmp_path / "children.conf"
    inv.write_text("zero2\n", encoding="utf-8")
    monkeypatch.setattr(server_mod, "INVENTORY_PATH", inv)
    monkeypatch.setattr(server_mod, "HIDDEN_PATH", tmp_path / "hidden.json")
    monkeypatch.setattr(server_mod, "SITE_ENV", tmp_path / "site.env")
    monkeypatch.setattr(server_mod, "resolve_inventory_ips", lambda entries: {})
    monkeypatch.setattr(server_mod, "read_neighbors", lambda: [])
    monkeypatch.setattr(server_mod, "load_known_macs", lambda: {})
    srv, port = _start_server(monkeypatch, lambda req: {"ok": True})
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/fleet")
        r = conn.getresponse()
        assert r.status == 200
        body = json.loads(r.read())
        conn.close()
        for k in ("steps", "migrate", "candidates", "suggested_hostname", "blocked_reason"):
            assert k not in body
        dumped = json.dumps(body).lower()
        assert "psk" not in dumped
        assert body["hidden"] == []
    finally:
        srv.shutdown()
