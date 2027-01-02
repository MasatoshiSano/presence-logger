"""Settings shared by the people counter and its desktop setup dialog."""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re


@dataclass(frozen=True)
class PeopleConfig:
    table_name: str
    station: tuple[str, str, str]
    interval_seconds: int
    roi: tuple[float, float, float, float]
    score_threshold: float = .5

    @classmethod
    def from_dict(cls, data: dict) -> "PeopleConfig":
        if not isinstance(data, dict):
            raise ValueError("設定はJSONオブジェクトで指定してください")
        table = data.get("table_name", "")
        if not isinstance(table, str) or not re.fullmatch(r"[A-Z][A-Z0-9_$#]{0,63}", table):
            raise ValueError("Oracleの書き込み先テーブル名を指定してください")
        station = data.get("station")
        if (not isinstance(station, list) or len(station) != 3 or
                any(not isinstance(value, str) or not value.strip() or len(value.encode()) > 128
                    for value in station)):
            raise ValueError("設備識別情報を3項目指定してください")
        interval = data.get("interval_seconds")
        if type(interval) is not int or not 1 <= interval <= 86400:
            raise ValueError("送信間隔は1～86400秒の整数で指定してください")
        roi = data.get("roi")
        if (not isinstance(roi, list) or len(roi) != 4 or
                any(type(value) not in (float, int) or not math.isfinite(value) for value in roi)):
            raise ValueError("画角を左・上・右・下の4座標で指定してください")
        left, top, right, bottom = roi
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError("画角は0～1の範囲内で、幅と高さを正にしてください")
        threshold = data.get("score_threshold", .5)
        if type(threshold) not in (int, float) or not math.isfinite(threshold) or not .1 <= threshold <= .9:
            raise ValueError("検出感度の判定基準は10～90%にしてください")
        return cls(table, tuple(station), interval, tuple(roi), float(threshold))

    @classmethod
    def load(cls, path: Path) -> "PeopleConfig":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


def verify_route(path: Path, table_name: str) -> str:
    """Require one configured Oracle profile; never guess an offline destination."""
    import yaml
    from services.bridge.src.record import target_key
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    profiles = data.get("profiles", {}) if isinstance(data, dict) else {}
    if not isinstance(profiles, dict) or len(profiles) != 1:
        raise ValueError("人数計測にはOracle接続プロファイルが1つの親機が必要です")
    profile_name, profile = next(iter(profiles.items()))
    oracle = profile.get("oracle", {}) if isinstance(profile, dict) else {}
    if (not isinstance(oracle, dict) or not isinstance(oracle.get("record_tables", []), list) or
            table_name not in [oracle.get("table_name"), *oracle.get("record_tables", [])]):
        raise ValueError("指定テーブルが親機のOracle書き込み許可リストにありません")
    for key in ("client_mode", "auth_mode", "host", "port", "service_name", "dsn", "user"):
        if isinstance(oracle.get(key), str) and "${" in oracle[key]:
            raise ValueError("Oracleの接続先に未解決の環境変数があります")
    return target_key(profile_name, dict(profile, oracle=dict(oracle, table_name=table_name)))
