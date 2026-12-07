"""harness 事务解析与 golden model 比对（从 multi_port.py 拆出）。

`emitters/multi_port.py` 曾长到 3100+ 行，混杂了**规划**（plan_harness /
validate_phases）、**SV 渲染**（render_harness / _drive_block）、**HTML 报告**
（render_domain_map_html）与**事务比对**（parse / compare）四块职责，改动任何
一处都要通读数千行。本模块把**事务比对**这块抽出来 —— 它只依赖 json / re 与
typing，与渲染、规划完全无耦合，是最干净的切分边界。

## 职责

* `parse_harness_transactions`：从 harness 的 stdout 解析 `HARNESS_TXN` 记录。
* `compare_transactions`：把实录事务与**调用方提供的**参考事务逐条比对。
* `tool_compare_harness_transactions`：MCP 工具入口（`compare_harness_transactions`）。

## 兼容性

`multi_port.py` 仍 re-export 这三个符号 —— 既有测试与 registry 的
`from .emitters.multi_port import ...` 不受影响。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..core.types import err_result, ok_result


def parse_harness_transactions(log_text: str, *,
                               observed_only: bool = True) -> List[Dict[str, Any]]:
    """从 harness 的 stdout 里解析出事务记录。

    ## `observed_only`：默认只返回**带数据**的观测事务

    生成物会打两类 `HARNESS_TXN` 行：

      * `"observed": true` + `"data": "<hex>"` —— 握手完成且读到了载荷；
      * `"observed": false`                 —— 握手完成了，但该接口没有数据
        角色（例如只暴露 valid/ready）。这类记录证明"发生了一次握手"，
        **却没有携带任何可核对的值**。

    旧实现把两者一起返回，调用方拿 `compare_transactions(txns, expected)`
    时数量必然对不上（实测 12 条记录里 6 条不含 data，比对报"传输数量
    不符" —— 根因是调用方把不含数据的记录当成了事务，而报告只字未提）。

    默认只返回观测事务，与 `checks` 的口径一致（"核对到的确定值"）。
    需要看全部握手事件时传 `observed_only=False`。
    """
    return _parse_txn_log(log_text, observed_only=observed_only)


def _parse_txn_log(log_text: str, *,
                   observed_only: bool = True) -> List[Dict[str, Any]]:
    """`parse_harness_transactions` 的实现体（保留旧文档字符串结构）。

    harness 每次成功握手打一行：
        HARNESS_TXN {"iface": "axi4_stream:s0_axis", "kind": "axi4_stream",
                     "group": "s0_axis", "sig": "tdata", "data": 4096,
                     "edge": 1}

    本函数把这些行还原成 Python 列表，供调用方的 golden model 比对。
    解析不出 JSON 的行**跳过而不是抛异常** —— 仿真日志里混有 DUT 自己的
    `$display` 输出是常态，不能因为一行读不懂就整体失败。
    """
    out: List[Dict[str, Any]] = []
    for line in (log_text or "").splitlines():
        idx = line.find("HARNESS_TXN")
        if idx < 0:
            continue
        payload = line[idx + len("HARNESS_TXN"):].strip()
        if not payload.startswith("{"):
            continue
        try:
            rec = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if isinstance(rec, dict):
            _dv = rec.get("data")
            if isinstance(_dv, str):
                _s = _dv.strip()
                rec["data_hex"] = _s.lower()
                if re.fullmatch(r"[0-9a-fA-F]+", _s):
                    rec["data"] = int(_s, 16)
                else:
                    rec["has_unknown"] = True
            # **`observed` 显式字段优先，缺失时退回"有没有 data"的推断**
            # （旧生成物没有这个字段，不能让它们突然全部消失）。
            _obs = rec.get("observed")
            if _obs is None:
                _obs = ("data" in rec)
            if observed_only and not _obs:
                continue
            rec["observed"] = bool(_obs)
            out.append(rec)
    return out


def compare_transactions(
    actual: Sequence[Dict[str, Any]],
    expected: Sequence[Dict[str, Any]],
    *,
    keys: Sequence[str] = ("iface", "data"),
) -> Dict[str, Any]:
    """把 harness 实录的事务与**调用方给的**参考事务逐条比对。

    ## 为什么参考事务必须由调用方提供

    工具不可能知道 `out_data` 应该是 `s0_data + s1_data` 还是 CRC、还是别的
    变换 —— 那是**设计意图**，只有写测试的人（或 LLM 从规格推导）知道。
    硬编码一个猜测的参考模型会产生两种坏结果：猜错 -> 大量假失败让工具不可用；
    猜对 -> 假通过，比没有更危险。

    ## 比对语义

    * 按 `keys` 抽取可比较字段（默认 `iface` + `data`）组成元组序列；
    * **顺序敏感**（事务流的顺序是行为的一部分）；
    * 数量不等直接判失败（少一条 = 丢了传输，多一条 = 多了传输，都是缺陷）；
    * 返回首个不匹配位置的详细信息（而不是只给一句 "mismatch"）。

    返回 `{ok, matched, total_expected, total_actual, first_mismatch}`。
    """
    def _norm(val: Any) -> Any:
        if isinstance(val, str):
            _s = val.strip()
            if _s.lower().startswith("0x") and re.fullmatch(r"0[xX][0-9a-fA-F]+", _s):
                return int(_s, 16)
            if re.fullmatch(r"[0-9a-fA-F]+", _s) and any(c in "abcdefABCDEF" for c in _s):
                return int(_s, 16)
        return val

    # **空 keys / 全不存在的 keys 必须拒绝**，否则比对退化成"什么都不比"。
    #
    # `_sig()` 对缺失字段返回 None，于是 keys 里全是 `rec.get(k)` 取不到的名字
    # 时，每条记录都变成同一个 `(None, None, ...)` —— 任意两份事务列表都会
    # "完全相等"，`ok=True`。实测：
    #
    #     compare_transactions([{iface:a,data:1}, {iface:b,data:2}],
    #                          [{iface:z,data:99}, {iface:y,data:98}],
    #                          keys=())        -> ok=True, matched=2
    #     compare_transactions(..., keys=("nosuchfield",)) -> ok=True
    #
    # 这是最危险的一类假通过：调用方以为做了比对、工具也回了 ok，实际一个
    # 字段都没比。参考模型全错也会通过。
    #
    # 拒绝而不是"回退到默认 keys"：调用方显式传了 keys，说明它想比特定字段；
    # 那个字段不存在是**调用方的错误**，静默改判据会让它永远不知道自己的
    # 参考模型其实没被检查。
    _keys = tuple(str(k) for k in keys)
    if not _keys:
        result_empty: Dict[str, Any] = {
            "ok": False, "matched": 0,
            "total_expected": len(expected), "total_actual": len(actual),
            "first_mismatch": {
                "index": 0,
                "reason": ("keys is empty: nothing would be compared, so every "
                           "transaction pair would trivially match. Pass at least "
                           "one field name (default is ('iface', 'data'))."),
            },
            "keys": [],
        }
        return result_empty
    # **两边都没有事务时直接判等**：空序列 == 空序列，这是有效结论。
    # 此时字段存在性无从判断（一条记录都没有），不能因此报"字段不存在"——
    # 那会把合法的"两边都空"变成失败。
    if not actual and not expected:
        return {
            "ok": True, "matched": 0,
            "total_expected": 0, "total_actual": 0,
            "first_mismatch": None, "keys": list(_keys),
        }
    _present = {k for k in _keys
                if any(k in (r or {}) for r in list(actual) + list(expected))}
    _missing = [k for k in _keys if k not in _present]
    if _missing:
        return {
            "ok": False, "matched": 0,
            "total_expected": len(expected), "total_actual": len(actual),
            "first_mismatch": {
                "index": 0,
                "reason": (f"key(s) {_missing} appear in NO transaction on either "
                           f"side, so those fields cannot be compared. Available "
                           f"fields: "
                           f"{sorted({k for r in list(actual) + list(expected) for k in (r or {})})}. "
                           f"Refusing to report a pass on fields that do not exist."),
            },
            "keys": list(_keys),
        }

    # **含 X/Z 的载荷不能参与"相等"判定**：`x` 与 `x` 相等等于
    # "未定义 == 未定义"，一个什么都没核对到的比对会 `ok=True`
    # （实测 changelog 221：两边都是 `xxxxxxxx` 时返回 ok=True, matched=1）。
    #
    # 这与 218/220 同一条原则：**未定义不是值**。整条记录里只要有一个
    # X 载荷，就该报"实际侧无法比对"，而不是拿它去和参考模型配对。
    #
    # **P1 修复（审查 332）**：判定 X/Z 前先剥离合法的 `0x`/`0X` 前缀。旧实现
    # 直接 `.find("x")` 会命中 `0x1234` 前缀里的 x，把**合法十六进制数据**误判
    # 为含 X/Z（实测 `data="0x1234"` 两边相同却返回 ok=False）。`_norm()` 在
    # L126 明文支持 `0x...`，这里必须口径一致 —— 只对不匹配
    # `^(0[xX])?[0-9a-fA-F]+$` 的字符串做 X/Z 判定。
    def _has_xz(s: str) -> bool:
        s = s.strip().lower()
        if re.fullmatch(r"(0[xX])?[0-9a-fA-F]+", s):
            return False
        return "x" in s or "z" in s

    _x_idx = [i for i, r in enumerate(actual)
              if any(_has_xz(str((r or {}).get(k, "")))
                     for k in _keys if k == "data")]
    if _x_idx:
        return {
            "ok": False,
            "matched": 0,
            "total_expected": len(expected),
            "total_actual": len(actual),
            "first_mismatch": {
                "index": _x_idx[0],
                "reason": ("the actual transaction carries `x`/`z` in its payload, "
                           "so it has no defined value to compare. `x == x` is NOT "
                           "a match - it means the DUT drove nothing readable. "
                           "Fix the DUT/reset so the payload is defined, or "
                           "exclude those interfaces from this comparison."),
                "actual": dict(actual[_x_idx[0]] or {}),
            },
            "keys": list(_keys),
        }

    def _sig(rec: Dict[str, Any]) -> Tuple[Any, ...]:
        return tuple(_norm(rec.get(k)) if k == "data" else rec.get(k) for k in _keys)

    exp = [_sig(r) for r in expected]
    act = [_sig(r) for r in actual]

    result: Dict[str, Any] = {
        "ok": True,
        "matched": 0,
        "total_expected": len(exp),
        "total_actual": len(act),
        "first_mismatch": None,
        "keys": list(keys),
    }
    if len(exp) != len(act):
        result["ok"] = False
        result["first_mismatch"] = {
            "index": min(len(exp), len(act)),
            "reason": ("transaction count differs: the DUT produced a "
                       "different number of transfers than the reference "
                       "model (a missing transfer means data was dropped, an "
                       "extra one means a spurious transfer)"),
            "expected_count": len(exp),
            "actual_count": len(act),
        }
        # 仍然统计能对上的前缀长度，便于定位
        n = 0
        while n < min(len(exp), len(act)) and exp[n] == act[n]:
            n += 1
        result["matched"] = n
        return result

    # B905：显式 strict=False。长度不等已在上面单独 return（"transaction count
    # differs"），走到这里的 exp/act 必然等长；内层 dict(zip(keys, rec)) 的 keys
    # 与记录字段数也可能不严格对应（记录可含额外字段）。显式写出意图，消除
    # "zip 静默截断" 的隐患提示。
    for i, (e, a) in enumerate(zip(exp, act, strict=False)):
        if e != a:
            result["ok"] = False
            result["first_mismatch"] = {
                "index": i,
                "expected": dict(zip(keys, e, strict=False)),
                "actual": dict(zip(keys, a, strict=False)),
                "reason": "transaction payload differs at this position",
            }
            result["matched"] = i
            return result

    result["matched"] = len(exp)
    return result


def tool_compare_harness_transactions(
    actual_log: Optional[str] = None,
    actual_txns: Optional[List[Dict[str, Any]]] = None,
    expected_txns: Optional[List[Dict[str, Any]]] = None,
    keys: Optional[List[str]] = None,
    include_unobserved: bool = False,
) -> Dict[str, Any]:
    """MCP 工具入口：解析 HARNESS_TXN 仿真日志并与 golden model 期望事务比对。

    `include_unobserved` 默认为 False：只比对**带数据**的观测事务。生成物对
    没有 data 角色的接口也会打 `HARNESS_TXN`（仅证明握手发生），把它们混进
    比对会让数量不符、报"传输数量不符"而根因是记录语义不同
    （changelog 221）。需要看全部握手事件时置 True。
    """

    if actual_txns is None and actual_log is None:
        return err_result(
            "compare_harness_transactions",
            "Provide either actual_log (raw simulation stdout) or actual_txns (parsed list).",
        )
    parsed = (list(actual_txns) if actual_txns is not None
              else parse_harness_transactions(actual_log or "",
                                              observed_only=not include_unobserved))
    if expected_txns is None:
        return ok_result(
            "compare_harness_transactions",
            {
                "parsed_count": len(parsed),
                "transactions": parsed,
                "compared": False,
                "include_unobserved": bool(include_unobserved),
            },
        )
    cmp_keys = tuple(keys) if keys else ("iface", "data")
    diff = compare_transactions(parsed, expected_txns, keys=cmp_keys)
    return ok_result(
        "compare_harness_transactions",
        {
            "parsed_count": len(parsed),
            "compared": True,
            **diff,
        },
    )
