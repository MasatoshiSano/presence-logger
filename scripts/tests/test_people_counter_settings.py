"""Setup wizard logic without an Oracle connection or real desktop."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.tests.shellhelp import REPO_ROOT

spec=importlib.util.spec_from_file_location('people_settings',REPO_ROOT/'scripts/people-counter-settings.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

SAVED={'table_name':'','station':['','',''],'interval_seconds':60,'roi':[0,0,1,1]}
PARENT={'tables':['MOCK_COUNT','MOCK_EXTRA'],'station':['1','2','3']}


def test_choices_from_parent_and_selection_only():
    destinations,stations,intervals=module.selection_options(PARENT,SAVED)
    assert list(destinations.values())==['MOCK_COUNT','MOCK_EXTRA']
    assert list(stations.values())==[['1','2','3']]
    assert module.selected_label(destinations,'',first=True)==''
    assert module.selected_label(stations,None,first=True)
    data=module.build_selection(destinations,stations,intervals,next(iter(destinations)),next(iter(stations)),
                                '1分ごと（標準）',[.1,.2,.8,.9],.3)
    assert data=={'table_name':'MOCK_COUNT','station':['1','2','3'],'interval_seconds':60,'roi':[.1,.2,.8,.9],'score_threshold':.3}


def test_saved_configuration_is_preserved_as_selection():
    saved=dict(SAVED,table_name='MOCK_EXTRA',station=['4','5','6'],interval_seconds=73)
    destinations,stations,intervals=module.selection_options(PARENT,saved)
    assert module.selected_label(destinations,'MOCK_EXTRA')
    assert module.selected_label(stations,['4','5','6'],first=True)==''
    assert ['4','5','6'] not in stations.values()
    assert intervals[module.selected_label(intervals,73)]==73


@pytest.mark.parametrize('parent',[{}, {'tables':[], 'station':['1','2','3']},
    {'tables':['BAD;DROP'],'station':['1','2','3']}, {'tables':['MOCK'],'station':['1','','3']},
    {'tables':['MOCK'],'station':['1','${UNKNOWN}','3']}])
def test_missing_or_invalid_parent_registration_rejected(parent):
    with pytest.raises(ValueError):module.selection_options(parent,SAVED)


def fake_settings():
    destinations,stations,intervals=module.selection_options(PARENT,SAVED)
    obj=object.__new__(module.Settings)
    obj.saved=SAVED.copy();obj.destinations=destinations;obj.stations=stations;obj.intervals=intervals
    obj.table=SimpleNamespace(get=lambda:next(iter(destinations)))
    obj.station=SimpleNamespace(get=lambda:next(iter(stations)))
    obj.interval=SimpleNamespace(get=lambda:'1分ごと（標準）')
    obj.threshold=SimpleNamespace(get=lambda:"30")
    obj.roi=[.1,.2,.8,.9];obj.window=None
    return obj


def test_changed_allowlist_prevents_save(monkeypatch,tmp_path):
    settings=fake_settings();target=tmp_path/'existing.json';target.write_text('preserve')
    monkeypatch.setattr(module,'CONFIG',target)
    monkeypatch.setattr(module,'read_parent_choices',lambda:{'tables':['OTHER'],'station':['1','2','3']})
    with pytest.raises(ValueError,match='変更'):
        settings.save()
    assert target.read_text()=='preserve'


def test_save_uses_only_selected_values_and_never_starts(monkeypatch,tmp_path):
    settings=fake_settings();target=tmp_path/'settings.json'
    monkeypatch.setattr(module,'CONFIG',target)
    monkeypatch.setattr(module,'read_parent_choices',lambda:PARENT)
    monkeypatch.setattr(module,'running',lambda _:False)
    monkeypatch.setattr(module,'messagebox',SimpleNamespace(showinfo=lambda *a,**k:None),raising=False)
    monkeypatch.setattr(module,'command',lambda *a,**k:pytest.fail('must not start or write to Oracle'))
    settings.save()
    assert module.PeopleConfig.load(target).table_name=='MOCK_COUNT'
    assert module.PeopleConfig.load(target).roi==(.1,.2,.8,.9)
    assert module.PeopleConfig.load(target).score_threshold==.3


def test_read_parent_choices_does_not_expose_docker_error(monkeypatch):
    import subprocess
    def broken(*a,**k):raise subprocess.CalledProcessError(1,a,stderr='private profile value')
    monkeypatch.setattr(module,'command',broken)
    with pytest.raises(RuntimeError,match='登録済み記録先') as raised:
        module.read_parent_choices()
    assert 'private' not in str(raised.value)


def test_changed_single_destination_is_not_auto_selected():
    saved=dict(SAVED,table_name='OLD',station=['9','9','9'])
    destinations,stations,intervals=module.selection_options({'tables':['NEW'],'station':['1','2','3']},saved)
    assert module.selected_label(destinations,'OLD',first=True)==''
    assert module.selected_label(stations,saved['station'],first=True)==''


def test_saved_station_cannot_self_authorize_after_parent_change(monkeypatch):
    settings=fake_settings();settings.saved=dict(SAVED,station=['1','2','3'])
    monkeypatch.setattr(module,'read_parent_choices',lambda:{'tables':['MOCK_COUNT'],'station':['4','5','6']})
    with pytest.raises(ValueError,match='変更'):
        settings.validated_data()


def test_start_requires_saved_identical_setup(monkeypatch,tmp_path):
    settings=fake_settings();target=tmp_path/'settings.json';target.write_text('{"table_name":"OLD","station":["1","2","3"],"interval_seconds":60,"roi":[0,0,1,1]}')
    original=target.read_bytes()
    monkeypatch.setattr(module,'CONFIG',target)
    monkeypatch.setattr(module,'read_parent_choices',lambda:PARENT)
    monkeypatch.setattr(module,'running',lambda name:name in ('presence-bridge','presence-mosquitto'))
    monkeypatch.setattr(module.Settings,'check_camera',lambda _:None)
    original_is_file=Path.is_file
    monkeypatch.setattr(Path,'is_file',lambda self:True if str(self)=='/var/lib/presence-logger/presence-hub-public.key' else original_is_file(self))
    monkeypatch.setattr(module,'command',lambda *a,**k:pytest.fail('must not start'))
    with pytest.raises(ValueError,match='設定を保存'):
        settings.start()
    assert target.read_bytes()==original


def test_start_rechecks_file_modified_during_confirmation(monkeypatch,tmp_path):
    import json
    settings=fake_settings();target=tmp_path/'settings.json';target.write_text(json.dumps(settings.selected_data()))
    monkeypatch.setattr(module,'CONFIG',target)
    monkeypatch.setattr(module,'read_parent_choices',lambda:PARENT)
    monkeypatch.setattr(module,'running',lambda name:name in ('presence-bridge','presence-mosquitto'))
    monkeypatch.setattr(module.Settings,'check_camera',lambda _:None)
    original_is_file=Path.is_file
    monkeypatch.setattr(Path,'is_file',lambda self:True if str(self)=='/var/lib/presence-logger/presence-hub-public.key' else original_is_file(self))
    changed=dict(settings.selected_data(),table_name='MOCK_EXTRA')
    def confirm(*a,**k):
        target.write_text(json.dumps(changed));return True
    monkeypatch.setattr(module,'messagebox',SimpleNamespace(askyesno=confirm),raising=False)
    monkeypatch.setattr(module,'command',lambda *a,**k:pytest.fail('must not start changed setup'))
    with pytest.raises(ValueError,match='確認中'):
        settings.start()
    assert json.loads(target.read_text())==changed


@pytest.mark.parametrize("invalid", [True, "0.3", 0, 1, float("nan"), float("inf")])
def test_invalid_sensitivity_rejected(invalid):
    with pytest.raises(ValueError):
        module.PeopleConfig.from_dict(dict(SAVED, table_name="MOCK_COUNT", station=["1","2","3"], score_threshold=invalid))

def test_legacy_sensitivity():
    assert module.PeopleConfig.from_dict(dict(SAVED,table_name="MOCK_COUNT",station=["1","2","3"])).score_threshold==.5


def test_old_image_rejected(monkeypatch):
    settings=fake_settings()
    monkeypatch.setattr(module,'CAMERA',str(REPO_ROOT/'config/people-counter.json.example'))
    monkeypatch.setattr(module,'running',lambda _:False)
    monkeypatch.setattr(module,'command',lambda *a,**k:'{}')
    with pytest.raises(RuntimeError,match='版が一致'):
        settings.check_camera()
