# 342 · 审计续轮：remote.py SSH/SCP 对抗实测通过 + 新建 E018（契约数值 NaN/Inf 污染）

## 本轮做了什么（"继续"指令的延伸审计）

1. **`eda/remote.py` 对抗实测（24 个对抗用例全部被拒）**
   - 实测确认 SSH/SCP 注入防护 airtight：host 注入（`x; touch /tmp/PWNED;`、
     `h\n` 换行截断、`-Fevil.cfg`/`-oProxyCommand` 选项注入、`h$(id)`、
     `h | cat`）、tag 越界（`..`/`.`/`-evil` 触发 `rm -rf $WORK` 越界）、
     script 名注入（`-Sfoo.sh` scp 选项、`a/b.sh`、`a;b.sh`）、
     remote_work_dir 越界（`/`/`~`/`~/work/..`/`/dev/shm/..`/`-x`）共 24 例，
     全部被白名单拒绝，0 例被接受。

2. **新发现并修复：契约数值字段 NaN/Inf 污染 IR（新 P1-9）**
   `core/validator.py` 里 `freq_mhz` / `min_rtl_coverage` /
   `min_mutation_score` 直接 `float()`：
   - `freq_mhz='nan'` 无损进入 IR，污染 cocotb `Clock()` 时基（`1000/nan`=nans，
     仿真无法就绪）；实测复现确认。
   - `min_rtl_coverage='nan'` 让 `score < nan` 恒 False —— 12% 真实覆盖率
     照样通过 90% 门槛，数值门禁被静默失效。
   修法：新增 `_finite_float()`（validator.py），三处统一收口，非有限值报
   诊断码 **E018**（E016→E020 空档），拒绝而非污染。

3. **登记 E018**：docs/FEATURES.md 码表 + 说明段 + wheel 内 `_data/FEATURES.md`
   快照同步。

4. **回归测试**：tests/test_audit_p0p1p2.py 新增 `test_p11_contract_numeric_must_be_finite`
   （正常契约不误伤、三类异常值全部 E018 拒绝）。

## 验证
- 全套审计回归 11/11（含新 P2-11）；
- `check_diag_coverage --strict` 96/96 100%；
- ruff 全过、verify_invariants --fast 5/5 层、check_test_discovery 33/33。