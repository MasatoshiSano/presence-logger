import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace


def test_missing_child_ap_starts_internal_only(tmp_path):
    file = Path(__file__).parents[1] / "start_stack.py"
    spec = spec_from_file_location("local_start", file)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[:3] == ["docker", "compose", "config"]:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {
                        "services": {
                            "mosquitto": {"ports": [{"target": 1883, "host_ip": "10.42.0.1"}]}
                        }
                    }
                ),
            )
        if args[:2] == ["ip", "-j"]:
            return SimpleNamespace(returncode=0, stdout="[]")
        if "config" in args:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"services": {"mosquitto": {}}}))
        return SimpleNamespace(returncode=0, stdout="")

    ok, reason = mod.start_stack(tmp_path, run=run, allow_local_only=True)
    assert ok
    assert "internal MQTT only" in reason
    assert [
        "docker",
        "compose",
        "-f",
        "docker-compose.yml",
        "up",
        "-d",
        "--no-build",
        "--pull",
        "never",
    ] in calls


def test_portable_does_not_publish_on_unrelated_interface(tmp_path):
    (tmp_path/".portable-role").write_text("hub\n")
    file=Path(__file__).parents[1]/"start_stack.py"
    spec=spec_from_file_location("portable_start",file)
    mod=module_from_spec(spec);spec.loader.exec_module(mod)
    calls=[]
    def run(args,**kwargs):
        calls.append(args)
        if args[:3]==["docker","compose","config"]:
            return SimpleNamespace(returncode=0,stdout=json.dumps({"services":{"mosquitto":{"ports":[{"target":1883,"host_ip":"10.42.0.1"}]}}}))
        if args[:2]==["ip","-j"]:
            return SimpleNamespace(returncode=0,stdout=json.dumps([{"ifname":"eth0","addr_info":[{"local":"10.42.0.1"}]}]))
        if "config" in args:
            return SimpleNamespace(returncode=0,stdout=json.dumps({"services":{"mosquitto":{}}}))
        return SimpleNamespace(returncode=0,stdout="")
    ok,reason=mod.start_stack(tmp_path,run=run,allow_local_only=True)
    assert ok and "internal MQTT only" in reason
    assert ["docker","compose","-f","docker-compose.yml","up","-d","--no-build","--pull","never"] in calls
