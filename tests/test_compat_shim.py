"""域重组兼容层 `_compat_shim` 的行为守卫（changelog 338/339）。

## 为什么单独一份

架构重组把实现迁进域子包（``report/`` / ``validation/`` / ``rtl/`` / ``eda/``），
旧路径 ``fpga_toolbox/<模块>.py`` 变成**别名 shim**。这个设计有两个极易回归的
关键点，本文件守住它们：

1. **别名必须是「同一模块对象」**：``install_alias`` 把 ``sys.modules[旧名]``
   换成实现对象本身。若退化成「``import *`` + re-export 的转发」，测试对旧路径
   的 monkeypatch 就打在 shim 副本上、影响不到实现 —— ``test_regression`` 的
   E040 用例就是这么红的（实测踩过）。
2. **``_coverage_exempt`` 是可识别的豁免记号**：它标记「进程内不可达」的 CLI
   胶水函数（shim 的 ``_cli``、本模块的 ``run_impl_main``），让 Layer 4 覆盖率
   门禁把它们从分母剔除。本测试锁定它的装饰器语义（返回原函数、不改行为），
   防止有人把它改成会吞掉被装饰函数的实现。
"""

from __future__ import annotations

import sys
from pathlib import Path

# CI 用 `python tests/test_compat_shim.py` 从任意 cwd 跑，fpga_toolbox 不在
# sys.path 上 -> ModuleNotFoundError（真实 CI 抓到）。其它测试文件都有这段
# path bootstrap，把 repo root 插进去；本文件新增时漏了，补上。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_coverage_exempt_is_transparent_noop() -> None:
    """``@_coverage_exempt`` 必须原样返回被装饰函数，不改行为。

    它是给 Layer 4 门禁 AST 识别的**记号**，不是真正改写函数的装饰器。若有人
    误改成「返回 wrapper」或「返回 None」，被它标注的 ``run_impl_main`` / 各
    shim 的 ``_cli`` 会直接坏掉。
    """
    from fpga_toolbox._compat_shim import _coverage_exempt

    def _target(a, b=2):  # noqa: ANN001 - 测试用极简签名
        return a + b

    decorated = _coverage_exempt(_target)
    assert decorated is _target, (
        "_coverage_exempt 必须原样返回被装饰函数（它是给门禁识别的记号，"
        f"不是真装饰器）；got {decorated!r}")
    # 行为不变
    assert decorated(1, b=3) == 4
    assert decorated(2) == 4


def test_install_alias_makes_old_path_same_object_as_impl() -> None:
    """``install_alias`` 后，旧路径与实现必须是**同一模块对象**。

    这是 monkeypatch 能跨 shim 生效的根基。用一个**真实的临时实现模块**验证
    （``install_alias`` 要读实现的 ``__file__`` 来枚举顶层绑定，合成模块没有
    ``__file__`` 会 AttributeError），不碰真实工具模块（避免污染其它测试）。
    """
    import tempfile
    import types
    from pathlib import Path

    from fpga_toolbox import _compat_shim

    with tempfile.TemporaryDirectory() as td:
        # 写一个真实实现模块文件（install_alias 要读它的 __file__）
        impl_path = Path(td) / "_bbtest_impl_tmp.py"
        impl_path.write_text("value = 42\n\n\ndef get_value():\n    return value\n",
                             encoding="utf-8")
        impl_dir = str(impl_path.parent)
        sys.path.insert(0, impl_dir)
        try:
            old_name = "fpga_toolbox._bbtest_shim_tmp"
            impl_name = "_bbtest_impl_tmp"
            # shim 先占住旧名，再调 install_alias 把它换成实现对象
            sys.modules[old_name] = types.ModuleType(old_name)
            _compat_shim.install_alias(old_name, impl_name)
            got = sys.modules[old_name]
            assert got is sys.modules[impl_name], (
                "install_alias 必须让旧路径指向实现模块对象本身（同一对象），"
                f"否则 monkeypatch 旧路径影响不到实现；got {got!r}")
            # 通过旧名拿到的是实现的属性
            assert got.get_value() == 42
            # 在旧名上打桩，实现能看到（这才是 monkeypatch 生效的关键）
            got.value = 100
            assert sys.modules[impl_name].value == 100, (
                "打桩旧路径的属性必须反映到实现模块上（同一对象）")
        finally:
            sys.path.remove(impl_dir)
            sys.modules.pop("_bbtest_shim_tmp", None)
            sys.modules.pop("_bbtest_impl_tmp", None)


def main() -> int:
    test_coverage_exempt_is_transparent_noop()
    test_install_alias_makes_old_path_same_object_as_impl()
    print("ALL _compat_shim TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())