"""桩号格式迁移核心：第 1 版自由文本 -> 第 2 版按米位置。

第 1 版（v1）：来源不统一的自由文本，如 ``K09+025``、``9+025``、``北段临牌-BD07``。
第 2 版（v2）：可按米计算的位置，米值 ``meter = 千米数 * 1000 + 偏移量``，
并保留每条记录的原始输入文本，保证存量记录与评级引用可追溯。

判定规则：
- 符合 ``K?<千米>+<偏移(0-999)>`` 的正式桩号 -> 已核定，产出整数米值；
- 临牌等无法确定距离的自由文本 -> 待核，``meter`` 为 ``None``，
  绝不允许写成 0 米冒充已核定位置（``K0+000`` 本身合法，与待核严格区分）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# K 前缀可省略；千米数为非负整数，加号后偏移允许 1~3 位（即 0~999 米）。
_STAKE_PATTERN = re.compile(r"^\s*K?\s*(\d+)\s*\+\s*(\d{1,3})\s*$", re.IGNORECASE)

CONFIRMED = "confirmed"
PENDING = "pending_verification"

V2 = "v2"
V1_PENDING = "v1-pending"


@dataclass(frozen=True)
class StakeResolution:
    """单条桩号文本的判定结果。"""

    input_text: str
    status: str
    format_version: str
    meter: int | None
    kilometer: int | None
    offset: int | None
    canonical_text: str | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_text": self.input_text,
            "status": self.status,
            "format_version": self.format_version,
            "meter": self.meter,
            "kilometer": self.kilometer,
            "offset": self.offset,
            "canonical_text": self.canonical_text,
            "reason": self.reason,
        }


def parse_stake(text: Any) -> StakeResolution:
    """把一条自由文本桩号判定为 v2 米值位置或待核临牌。

    待核结果的 ``meter`` 恒为 ``None``，调用方不得将其改写为 0。
    """
    raw = "" if text is None else str(text)
    stripped = raw.strip()
    if not stripped:
        return StakeResolution(
            input_text=raw,
            status=PENDING,
            format_version=V1_PENDING,
            meter=None,
            kilometer=None,
            offset=None,
            canonical_text=None,
            reason="空桩号，无法确定米值，待人工核查",
        )

    match = _STAKE_PATTERN.match(stripped)
    if not match:
        return StakeResolution(
            input_text=raw,
            status=PENDING,
            format_version=V1_PENDING,
            meter=None,
            kilometer=None,
            offset=None,
            canonical_text=None,
            reason="非标准桩号自由文本（疑似临牌），无法确定米值，待人工核查",
        )

    kilometer = int(match.group(1))
    offset = int(match.group(2))
    meter = kilometer * 1000 + offset
    return StakeResolution(
        input_text=raw,
        status=CONFIRMED,
        format_version=V2,
        meter=meter,
        kilometer=kilometer,
        offset=offset,
        canonical_text=format_v2(meter),
        reason="已核定",
    )


def format_v2(meter: int) -> str:
    """把米值还原成规范 v2 桩号文本，如 9025 -> ``K9+025``。"""
    if meter < 0:
        raise ValueError("米值不能为负")
    kilometer, offset = divmod(int(meter), 1000)
    return f"K{kilometer}+{offset:03d}"
