"""启动工程选择必须同时到达可选外观和唯一试验台入口。"""

import sys
import types

import pytest

from skins import vehicle_for_design
from vehicle_designs import DESIGN_VEHICLES, vehicle_design


@pytest.mark.parametrize("design", DESIGN_VEHICLES)
def test_design_selects_matching_physical_model(design):
    model = vehicle_for_design(design.id, "sports")
    assert vehicle_design(model.physics_id).config is design.config


def test_same_hardware_keeps_selected_sedan():
    assert vehicle_for_design("game-tuned", "sedan").id == "sedan"


def test_unknown_design_is_not_replaced_by_another_car():
    with pytest.raises(ValueError, match="工程设计没有对应"):
        vehicle_for_design("unknown", "sports")


def test_lab_entry_passes_explicit_gr86_to_vehicle_lab(monkeypatch):
    import main

    created = []
    events = []

    class FakeLab:
        def __init__(self, **kwargs):
            created.append(kwargs)
            self.engine = types.SimpleNamespace(run=lambda: events.append("run"))

        def close(self):
            events.append("close")

    module = types.ModuleType("lab_application")
    module.VehicleLab = FakeLab
    monkeypatch.setitem(sys.modules, "lab_application", module)
    monkeypatch.setattr(sys, "argv", ["coastaldrive", "--lab", "--vehicle-design", "gr86-2022-premium-6mt"])
    assert main.main() == 0
    assert created[0]["workspace_vehicle"].design_id == "gr86-2022-premium-6mt"
    assert events == ["run", "close"]


def test_lab_entry_defaults_to_reference_rwd_when_no_workspace_vehicle(monkeypatch):
    import main
    from vehicle_workspace import WorkspaceVehicle

    created = []
    events = []

    class FakeLab:
        def __init__(self, **kwargs):
            created.append(kwargs)
            self.engine = types.SimpleNamespace(run=lambda: events.append("run"))

        def close(self):
            events.append("close")

    module = types.ModuleType("lab_application")
    module.VehicleLab = FakeLab
    monkeypatch.setitem(sys.modules, "lab_application", module)
    monkeypatch.setattr(WorkspaceVehicle, "load", lambda: None)
    monkeypatch.setattr(sys, "argv", ["coastaldrive", "--lab"])
    assert main.main() == 0
    assert created[0]["workspace_vehicle"].design_id == "reference-rwd"
    assert events == ["run", "close"]
