"""画面へ渡すJSONの組み立ての検証。

HTTPの配線ではなく、組み立てロジック(純関数)を検証する。
"""
import json
from pathlib import Path

from fleet_ui.collect import ChildStatus
from fleet_ui.discovery import Neighbor
from fleet_ui.server import build_fleet_view


def _neigh():
    return [
        Neighbor("10.42.0.52", "2c:cf:67:c1:1d:7b", "REACHABLE"),
        Neighbor("10.42.0.194", "88:a2:9e:30:5e:46", "REACHABLE"),
    ]


def test_known_child_appears_with_mac_as_key():
    view = build_fleet_view(
        neighbors=_neigh(),
        inventory_ips={"zero2": "10.42.0.52"},
        statuses={"10.42.0.52": ChildStatus(ip="10.42.0.52", hostname="pizero2w")},
    )
    assert [c["mac"] for c in view["children"]] == ["2c:cf:67:c1:1d:7b"]
    assert view["children"][0]["hostname"] == "pizero2w"


def test_unlisted_device_is_only_counted_not_offered():
    """名簿に無い端末は台数だけ。この画面から登録・SSH 探査はしない。"""
    view = build_fleet_view(
        neighbors=_neigh(), inventory_ips={"zero2": "10.42.0.52"}, statuses={},
    )
    assert view["unregistered_count"] == 1
    assert "candidates" not in view


def test_duplicate_sta_no_is_reported():
    """重複は Oracle でレコードが無警告に欠落する事故に直結するので必ず出す。"""
    view = build_fleet_view(
        neighbors=_neigh(),
        inventory_ips={"a": "10.42.0.52", "b": "10.42.0.194"},
        statuses={
            "10.42.0.52": ChildStatus(ip="10.42.0.52", hostname="a",
                                      id_names={"1": ["H", "T", "1"]}),
            "10.42.0.194": ChildStatus(ip="10.42.0.194", hostname="b",
                                       id_names={"1": ["H", "T", "1"]}),
        },
    )
    assert view["duplicates"]


def test_unresolved_entry_is_not_a_registration_candidate():
    """既存の子を新機と誤認すると、稼働中の機体を再プロビジョニングしかねない。"""
    view = build_fleet_view(
        neighbors=_neigh(),
        inventory_ips={"zero2": "10.42.0.52", "kodomo3": None},
        statuses={},
    )
    assert view["unregistered_count"] == 0
    assert any(c["entry"] == "kodomo3" and c["kind"] == "unresolved"
               for c in view["children"])


def test_view_has_no_registration_or_handoff_data():
    view = build_fleet_view(
        neighbors=_neigh(), inventory_ips={"zero2": "10.42.0.52"}, statuses={},
    )
    for k in ("steps", "migrate", "candidates", "blocked_reason", "suggested_hostname"):
        assert k not in view
    assert "psk" not in json.dumps(view).lower()


def test_unchecked_children_are_counted():
    """届かない子・局番号を読めない子を「重複なし」と同じ見た目にしない。"""
    view = build_fleet_view(
        neighbors=_neigh(),
        inventory_ips={"a": "10.42.0.52", "b": "10.42.0.194"},
        statuses={
            "10.42.0.52": ChildStatus(ip="10.42.0.52", hostname="a",
                                      id_names={"1": ["H", "T", "1"]}),
            "10.42.0.194": ChildStatus(ip="10.42.0.194", error="SSHで到達できません"),
        },
    )
    assert view["duplicates"] == []
    assert view["unchecked_count"] == 1


def test_index_html_is_a_monitor_without_add_features():
    html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "<title>フリート監視</title>" in html
    for gone in ("/api/step", "/api/adopt", "/api/migrate", "他のハブから引き継ぐ",
                 "新規登録", "取り込む", "WIFI_AP_PSK", "startWizard"):
        assert gone not in html
    assert "子をこのハブへ付ける" in html
    assert "/api/remove/preview" in html
    assert ".innerHTML" not in html
    assert "innerHTML =" not in html
