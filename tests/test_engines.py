"""The engine registry: names, what each one competes for, and the factory.

Small, because the module is small on purpose -- it is names and costs, and the two
things worth pinning are that it stays free of heavy imports and that `devices()` answers
the one question the composition rests on.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from pushtotalk import engines


def test_every_name_has_a_spec() -> None:
    assert set(engines.NAMES) == set(engines.SPECS)
    for name in engines.NAMES:
        assert engines.SPECS[name].name == name


def test_the_two_engines_are_on_different_devices() -> None:
    """The whole premise of running them together. If a future engine lands on cuda
    beside whisper, `devices()` is what has to say so -- and this test is what notices
    that the headline claim ("the companion is free in wall-clock terms") stopped
    applying to the default pair."""
    assert engines.SPECS[engines.WHISPER].device == "cuda"
    assert engines.SPECS[engines.GIGAAM].device == "cpu"


def test_devices_groups_by_what_each_engine_occupies() -> None:
    assert engines.devices([engines.WHISPER, engines.GIGAAM]) == {
        "cuda": [engines.WHISPER], "cpu": [engines.GIGAAM]}


def test_devices_reports_a_shared_device_as_one_bucket() -> None:
    assert engines.devices([engines.WHISPER, engines.WHISPER]) == {
        "cuda": [engines.WHISPER, engines.WHISPER]}


def test_devices_ignores_an_unknown_name() -> None:
    """A settings.json from a newer build: unknown names are dropped everywhere rather
    than raising -- see settings._effective_engine_list."""
    assert engines.devices(["nope"]) == {}


def test_an_unknown_name_raises_from_create_and_spec() -> None:
    with pytest.raises(ValueError, match="unknown engine"):
        engines.create("nope")
    with pytest.raises(ValueError, match="unknown engine"):
        engines.spec("nope")


def test_importing_it_pulls_in_neither_numpy_nor_onnxruntime() -> None:
    """`settings.py` imports this and `cli.py` imports `settings` for every command
    including `ptt stop`, so a module-level heavy import here would land in front of
    commands that never decode anything. A subprocess, because this interpreter has
    already imported numpy for other tests."""
    code = ("import sys; import pushtotalk.engines; "
            "print(int('numpy' in sys.modules), int('onnxruntime' in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.split() == ["0", "0"], out.stdout
