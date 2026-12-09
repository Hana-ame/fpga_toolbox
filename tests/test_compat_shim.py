"""域重组兼容层 `_compat_shim` 的行为守卫（changelog 338/339 + 代码/门禁解耦）。

本文件守住两件事：
1. **别名必须是「同一模块对象」**：``install_alias`` 把 ``sys.modules[旧名]``
   换成实现对象本身，确保测试对旧路径的 monkeypatch 作用到实现模块。
2. **代码与门禁单向解耦**：生产包 ``fpga_toolbox`` 不再定义或导出
   ``_coverage_exempt`` / ``_requires_tool`` 等门禁专用装饰器，所有覆盖率豁免
   统一收口在 ``scripts/gate_config.py``。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_production_package_has_no_gate_decorators() -> None:
    """生产包不得定义或导出门禁装饰器（单向依赖：scripts -> fpga_toolbox）。"""
    from fpga_toolbox import _compat_shim
    from fpga_toolbox.core import slang_backend

    assert not hasattr(_compat_shim, "_coverage_exempt"), (
        "_compat_shim 不应再包含 _coverage_exempt；覆盖率豁免应集中写在 scripts/gate_config.py"
    )
    assert not hasattr(slang_backend, "_requires_tool"), (
        "slang_backend 不应再包含 _requires_tool；工具门控清单应集中写在 scripts/gate_config.py"
    )


def test_install_alias_makes_old_path_same_object_as_impl() -> None:
    """``install_alias`` 后，旧路径与实现必须是**同一模块对象**。"""
    import tempfile
    import types

    from fpga_toolbox import _compat_shim

    with tempfile.TemporaryDirectory() as td:
        impl_path = Path(td) / "_bbtest_impl_tmp.py"
        impl_path.write_text("value = 42\n\n\ndef get_value():\n    return value\n",
                             encoding="utf-8")
        impl_dir = str(impl_path.parent)
        sys.path.insert(0, impl_dir)
        try:
            old_name = "fpga_toolbox._bbtest_shim_tmp"
            impl_name = "_bbtest_impl_tmp"
            sys.modules[old_name] = types.ModuleType(old_name)
            _compat_shim.install_alias(old_name, impl_name)
            got = sys.modules[old_name]
            assert got is sys.modules[impl_name], (
                "install_alias 必须让旧路径指向实现模块对象本身（同一对象），"
                f"否则 monkeypatch 旧路径影响不到实现；got {got!r}")
            assert got.get_value() == 42
            got.value = 100
            assert sys.modules[impl_name].value == 100, (
                "打桩旧路径的属性必须反映到实现模块上（同一对象）")
        finally:
            sys.path.remove(impl_dir)
            sys.modules.pop("_bbtest_shim_tmp", None)
            sys.modules.pop("_bbtest_impl_tmp", None)


def main() -> int:
    test_production_package_has_no_gate_decorators()
    test_install_alias_makes_old_path_same_object_as_impl()
    print("ALL _compat_shim TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
