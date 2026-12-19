"""Every platform must implement the full contract in vela/platform/base.py."""

import inspect
import sys

import pytest

from vela.platform import Platform, get_platform
from vela.platform.base import ActionResult
from vela.platform.fake import FakePlatform
from vela.platform.linux import LinuxPlatform
from vela.platform.windows import WindowsPlatform

ABSTRACT = sorted(Platform.__abstractmethods__)


@pytest.mark.parametrize("cls", [LinuxPlatform, WindowsPlatform, FakePlatform])
def test_implements_every_method(cls):
    missing = [m for m in ABSTRACT if m in getattr(cls, "__abstractmethods__", set())]
    assert not missing, f"{cls.__name__} is missing {missing}"
    cls()  # instantiable


@pytest.mark.parametrize("cls", [LinuxPlatform, WindowsPlatform, FakePlatform])
def test_signatures_match_contract(cls):
    for name in ABSTRACT:
        base_sig = inspect.signature(getattr(Platform, name))
        impl_sig = inspect.signature(getattr(cls, name))
        assert list(base_sig.parameters) == list(impl_sig.parameters), (
            f"{cls.__name__}.{name}{impl_sig} != contract {base_sig}"
        )


def test_get_platform_matches_os():
    plat = get_platform()
    expected = "windows" if sys.platform == "win32" else "linux"
    assert plat.name == expected


def test_action_result_helpers():
    assert ActionResult.success("hi", x=1) == ActionResult(True, "hi", {"x": 1})
    assert not ActionResult.fail("nope").ok
