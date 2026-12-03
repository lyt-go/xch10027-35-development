"""栖息地重叠图领域服务：相邻图层相交地块的异议办理、发布联动与复测派单。

业务规则：
- 异议单只落在实际相交的勘测地块上（同一所属海域 + 同一地块编号，且本地有图层或取样证据）。
- 其他海区同号地块（如另一个 P5）的样品不参与本地定图。
- 相交地块同轮只有一份可发布的底质结论，结论必须能溯源到测线或复测样品。
- 发布规程：允许保留正式核验过的旧测线先发布并加挂待复查项；复核未定稿时允许暂停。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

PARCEL_RE = re.compile(r"P\d+")
FRACTION_RE = re.compile(r"(粉砂|粘土|砂)(\d+(?:\.\d+)?)%")
RETEST_RE = re.compile(r"RT-(\d+)")


def parcels_of(text: str) -> list[str]:
    """从文本中解析地块编号（如 P5）。"""
    return PARCEL_RE.findall(text or "")


def substrate_class(text: str) -> str:
    """把底质描述或粒度组成归并成 砂质/泥质 两大类，便于冲突比对。"""
    t = (text or "").strip()
    if not t or t in ("待复测", "待测", "待定"):
        return ""
    fracs = {name: float(val) for name, val in FRACTION_RE.findall(t)}
    if fracs:
        sand = fracs.get("砂", 0.0)
        mud = fracs.get("粉砂", 0.0) + fracs.get("粘土", 0.0)
        return "砂质" if sand > mud else "泥质"
    if "泥" in t or "粉砂" in t or "粘土" in t:
        return "泥质"
    if "砂" in t:
        return "砂质"
    return t


class HabitatOverlapService(BaseModuleService):
    MODULE = "habitat_overlap"
    ENTITY = "重叠地块异议单"
    OPERATION_TERM = "领取异议单"
    ACTION_HOLD = None
    LIST_FIELDS = ["异议编号", "所属海域", "地块编号", "涉及图层", "原测线判读", "新取样判读",
                   "本轮结论", "结论溯源", "复查挂起", "复测单号", "备注说明"]
    REQUIRED_FIELDS = ["所属海域", "地块编号"]
    STATUS_ORDER = ["待领取", "核验中", "待复核", "已办结", "已暂停"]
    ACTION_RULES = {
        "领取异议单": "核验中",
        "沿原测线发布": "已办结",
        "加挂待复查": "待复核",
        "派单复测": "待复核",
        "登记复测结论": "已办结",
        "暂停复核": "已暂停",
        "恢复核验": "核验中",
        "开启新一轮": "待领取",
    }
    NEGATIVE_ACTIONS = []
    OPEN_STATUSES = ("待领取", "核验中", "待复核", "已暂停")
    TRANSITIONS = {
        "领取异议单": {"待领取"},
        "沿原测线发布": {"核验中"},
        "加挂待复查": {"核验中"},
        "派单复测": {"核验中", "待复核", "已暂停"},
        "登记复测结论": {"待复核"},
        "暂停复核": {"核验中", "待复核"},
        "恢复核验": {"已暂停"},
        "开启新一轮": {"已办结"},
    }

    # ── 关联数据查询 ──────────────────────────────────────

    @staticmethod
    def _layer_parcels(layer: dict) -> list[str]:
        return parcels_of(f"{layer.get('覆盖地块', '')}{layer.get('备注说明', '')}")

    def _layers_for(self, area: str, parcel: str) -> list[dict]:
        """实际覆盖该地块的本海区图层（其他海区的同号地块不算）。"""
        return [
            layer for layer in store.rows("habitat_map")
            if layer.get("覆盖海域") == area and parcel in self._layer_parcels(layer)
        ]

    def _samples_for(self, area: str, parcel: str) -> list[dict]:
        """本地块的沉积取样：采样站点必须落在本海区，其他海区同号样品不替本地定图。"""
        return [
            sample for sample in store.rows("sediment_analysis")
            if area and area in sample.get("采样站点", "")
            and parcel in parcels_of(sample.get("备注说明", ""))
        ]

    def _verified_layer(self, area: str, parcel: str) -> dict | None:
        return next(
            (layer for layer in self._layers_for(area, parcel)
             if layer.get("测线核验") == "正式核验"),
            None,
        )

    def _other_layers(self, area: str, parcel: str) -> list[dict]:
        """地块上除正式核验图层外的其余图层（按 id 排除，读库返回的是新对象）。"""
        verified = self._verified_layer(area, parcel)
        verified_id = verified.get("id") if verified else None
        return [
            layer for layer in self._layers_for(area, parcel)
            if layer.get("id") != verified_id
        ]

    # ── 冲突扫描：把实际相交地块上的底质冲突登成异议单 ──────────

    def _detect_conflict_pairs(self) -> list[tuple[str, str]]:
        pairs: set[tuple[str, str]] = set()
        layers = store.rows("habitat_map")
        for i, la in enumerate(layers):
            for lb in layers[i + 1:]:
                area = la.get("覆盖海域", "")
                if not area or area != lb.get("覆盖海域", ""):
                    continue
                ca, cb = substrate_class(la.get("底质类型", "")), substrate_class(lb.get("底质类型", ""))
                if not ca or not cb or ca == cb:
                    continue
                for parcel in sorted(set(self._layer_parcels(la)) & set(self._layer_parcels(lb))):
                    pairs.add((area, parcel))
        for sample in store.rows("sediment_analysis"):
            site = sample.get("采样站点", "")
            cls = substrate_class(sample.get("粒度组成", ""))
            if not cls:
                continue
            for parcel in parcels_of(sample.get("备注说明", "")):
                for layer in layers:
                    area = layer.get("覆盖海域", "")
                    if not area or area not in site:
                        continue
                    if parcel not in self._layer_parcels(layer):
                        continue
                    layer_cls = substrate_class(layer.get("底质类型", ""))
                    if layer_cls and layer_cls != cls:
                        pairs.add((area, parcel))
        return sorted(pairs)

    def _sync_conflicts(self) -> None:
        """把扫描到的冲突幂等写入重叠图（已领取的异议单不被覆盖）。"""
        pairs = self._detect_conflict_pairs()
        if not pairs:
            return
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            for area, parcel in pairs:
                self._ensure_ticket(rows, area, parcel)

    def _ensure_ticket(self, rows: list[dict], area: str, parcel: str) -> None:
        layers = self._layers_for(area, parcel)
        if not layers:
            return  # 异议必须落在实际相交的勘测地块上
        verified = self._verified_layer(area, parcel)
        others = self._other_layers(area, parcel)
        names = "↔".join(layer.get("图层名称", "") for layer in layers)
        original = verified.get("底质类型", "") if verified else ""
        incoming = ""
        for layer in others:
            cls = substrate_class(layer.get("底质类型", ""))
            if cls and cls != substrate_class(original):
                incoming = layer.get("底质类型", "")
                break
        if not incoming:
            for sample in self._samples_for(area, parcel):
                cls = substrate_class(sample.get("粒度组成", ""))
                if cls and cls != substrate_class(original):
                    incoming = cls
                    break
        ticket = next(
            (row for row in rows
             if row.get("所属海域") == area and row.get("地块编号") == parcel),
            None,
        )
        if ticket is None:
            ticket = {
                "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
                "异议编号": self._next_ticket_id(rows),
                "所属海域": area,
                "地块编号": parcel,
                "涉及图层": names,
                "原测线判读": original,
                "新取样判读": incoming,
                "本轮结论": "",
                "结论溯源": "",
                "复查挂起": "",
                "复测单号": "",
                "轮次": 1,
                "判读历史": [],
                "备注说明": f"{area}{parcel}地块底质判读冲突，待制图员领取核验",
                "status": "待领取",
                "pending": True,
                "abnormal": False,
            }
            rows.append(ticket)
        elif ticket.get("status") == "待领取":
            ticket["涉及图层"] = names or ticket.get("涉及图层", "")
            if original:
                ticket["原测线判读"] = original
            if incoming:
                ticket["新取样判读"] = incoming

    @staticmethod
    def _next_ticket_id(rows: list[dict]) -> str:
        numbers = [
            int(m.group(1))
            for row in rows
            if (m := re.fullmatch(r"OV-(\d+)", str(row.get("异议编号", ""))))
        ]
        return f"OV-{max(numbers, default=0) + 1:04d}"

    def _next_retest_id(self) -> str:
        numbers = [
            int(m.group(1))
            for row in store.rows("sediment_analysis")
            for m in [RETEST_RE.search(row.get("备注说明", ""))]
            if m
        ]
        numbers += [
            int(m.group(1))
            for row in store.rows(self.MODULE)
            if (m := RETEST_RE.search(str(row.get("复测单号", ""))))
        ]
        return f"RT-{max(numbers, default=0) + 1:04d}"

    # ── 列表与详情 ──────────────────────────────────────

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        self._sync_conflicts()
        items, total = super().list_entries(
            filters=filters, keyword=keyword, status=status, page=page, size=size)
        for item in items:
            area, parcel = item.get("所属海域", ""), item.get("地块编号", "")
            item["_link_layers"] = len(self._layers_for(area, parcel))
            item["_link_samples"] = len(self._samples_for(area, parcel))
        return items, total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        """详情页：原测线、各自样品、复测请求与实际曾使用的判读都可打开复查。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        detail = dict(entry)
        area, parcel = entry.get("所属海域", ""), entry.get("地块编号", "")
        detail["_layers"] = [
            {
                "id": layer.get("id"),
                "图层名称": layer.get("图层名称"),
                "底质类型": layer.get("底质类型"),
                "测线编号": layer.get("测线编号", ""),
                "测线核验": layer.get("测线核验", ""),
                "status": layer.get("status"),
            }
            for layer in self._layers_for(area, parcel)
        ]
        detail["_samples"] = [
            {
                "id": sample.get("id"),
                "采样站点": sample.get("采样站点"),
                "粒度组成": sample.get("粒度组成"),
                "分析人": sample.get("分析人"),
                "status": sample.get("status"),
                "备注说明": sample.get("备注说明"),
            }
            for sample in self._samples_for(area, parcel)
        ]
        retest = entry.get("复测单号", "")
        detail["_retests"] = [
            sample for sample in detail["_samples"]
            if retest and retest in sample["备注说明"]
        ]
        detail["_history"] = entry.get("判读历史", [])
        return detail

    # ── 登记：异议必须划到实际相交的勘测地块 ──────────────────

    def _create_entry(self, values: dict[str, Any]):
        values = dict(values)
        if not str(values.get("异议编号") or "").strip():
            values["异议编号"] = self._next_ticket_id(store.rows(self.MODULE))
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        area = str(values.get("所属海域", "")).strip()
        parcel = str(values.get("地块编号", "")).strip()
        rows = store.rows(self.MODULE)
        if any(row.get("所属海域") == area and row.get("地块编号") == parcel for row in rows):
            return None, [f"{area}{parcel}已存在异议单，同地块不重复立案"]
        layers = self._layers_for(area, parcel)
        samples = self._samples_for(area, parcel)
        if len(layers) < 2 and not (layers and samples):
            return None, ["实际相交证据（同海区同地块的相交图层或本地取样）"]
        entry, missing = super()._create_entry(values)
        if entry is not None:
            entry.setdefault("轮次", 1)
            entry.setdefault("判读历史", [])
        return entry, missing

    # ── 动作办理 ──────────────────────────────────────

    def run_action(self, entry_id: int, action: str):
        entry, message = super().run_action(entry_id, action)
        if entry is None:
            return None, message
        # 跨模块联动写库放在异议单事务之外，避免嵌套写事务。
        if action == "沿原测线发布":
            self._publish_verified_layer(entry)
            self._suspend_other_layers(entry)
            self._dispatch_retest(entry)
        elif action == "派单复测":
            self._dispatch_retest(entry)
        return self.get_entry(entry_id), message

    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") not in self.TRANSITIONS[action]:
            return None, (
                f"异议单{entry.get('异议编号', '')}当前为「{entry.get('status')}」，"
                f"不能{action}"
            )
        ok, message = self._check(action, entry)
        if not ok:
            return None, message
        if action == "派单复测" and entry.get("复测单号"):
            return entry, f"复测单{entry['复测单号']}已派发，无需重复派单"
        self._apply(action, entry, target)
        return entry, f"{self.ENTITY}{entry.get('异议编号', '')}已{action}"

    def _check(self, action: str, entry: dict) -> tuple[bool, str]:
        area, parcel = entry.get("所属海域", ""), entry.get("地块编号", "")
        if action == "沿原测线发布":
            if entry.get("本轮结论"):
                return False, (
                    f"{area}{parcel}本轮已有可发布结论（{entry['本轮结论']}），"
                    "同轮只有一份底质结论，请先开启新一轮"
                )
            if self._verified_layer(area, parcel) is None:
                return False, "没有正式核验过的原测线，不能沿原测线发布"
        elif action == "登记复测结论":
            retest = entry.get("复测单号", "")
            if not retest:
                return False, "尚未派单复测，无复测结论可登记"
            if entry.get("本轮结论"):
                return False, (
                    f"{area}{parcel}本轮已有可发布结论（{entry['本轮结论']}），"
                    "同轮只有一份底质结论，请先开启新一轮"
                )
            linked = [
                sample for sample in store.rows("sediment_analysis")
                if retest in sample.get("备注说明", "")
            ]
            local = [
                sample for sample in linked
                if area in sample.get("采样站点", "")
            ]
            if linked and not local:
                return False, (
                    f"复测样品不属于{area}，其他海区同号{parcel}的样品不能替本地定图"
                )
            ready = [
                sample for sample in local
                if sample.get("status") == "已复核"
                and substrate_class(sample.get("粒度组成", ""))
            ]
            if not ready:
                return False, "复测样品尚无已复核的粒度结果，暂不能登记结论"
        return True, ""

    def _apply(self, action: str, entry: dict, target: str) -> None:
        area, parcel = entry.get("所属海域", ""), entry.get("地块编号", "")
        entry["status"] = target
        entry["pending"] = target != "已办结"
        entry["abnormal"] = False
        today = date.today().isoformat()
        history = entry.setdefault("判读历史", [])
        if action == "沿原测线发布":
            layer = self._verified_layer(area, parcel)
            entry["本轮结论"] = layer.get("底质类型", "")
            entry["结论溯源"] = f"原测线{layer.get('测线编号', '')}".rstrip()
            others = self._other_layers(area, parcel)
            entry["复查挂起"] = "；".join(
                f"{l.get('图层名称', '')}：{l.get('底质类型', '')}判读待复查"
                for l in others
            )
            if not entry.get("复测单号"):
                entry["复测单号"] = self._next_retest_id()
            history.append({
                "时间": today, "动作": action,
                "判读": entry["本轮结论"], "溯源": entry["结论溯源"],
            })
        elif action == "加挂待复查":
            others = self._other_layers(area, parcel)
            entry["复查挂起"] = "；".join(
                f"{l.get('图层名称', '')}：{l.get('底质类型', '')}判读待复查"
                for l in others
            ) or entry.get("复查挂起", "")
            history.append({"时间": today, "动作": action, "判读": "", "溯源": ""})
        elif action == "派单复测":
            entry["复测单号"] = self._next_retest_id()
            history.append({
                "时间": today, "动作": action,
                "判读": "", "溯源": entry["复测单号"],
            })
        elif action == "登记复测结论":
            retest = entry["复测单号"]
            result = next(
                sample for sample in reversed(store.rows("sediment_analysis"))
                if retest in sample.get("备注说明", "")
                and area in sample.get("采样站点", "")
                and sample.get("status") == "已复核"
                and substrate_class(sample.get("粒度组成", ""))
            )
            entry["本轮结论"] = substrate_class(result.get("粒度组成", ""))
            entry["结论溯源"] = f"复测单{retest}"
            entry["复查挂起"] = ""
            history.append({
                "时间": today, "动作": action,
                "判读": entry["本轮结论"], "溯源": entry["结论溯源"],
            })
        elif action == "开启新一轮":
            entry["轮次"] = int(entry.get("轮次", 1)) + 1
            entry["本轮结论"] = ""
            entry["结论溯源"] = ""
            entry["复查挂起"] = ""
            entry["复测单号"] = ""
            history.append({
                "时间": today, "动作": action,
                "判读": "", "溯源": f"第{entry['轮次']}轮",
            })
        else:
            history.append({"时间": today, "动作": action, "判读": "", "溯源": ""})

    # ── 跨模块联动 ──────────────────────────────────────

    def _publish_verified_layer(self, ticket: dict) -> None:
        """保留正式核验过的旧测线：沿原测线把对应图层发布出去。"""
        area, parcel = ticket.get("所属海域", ""), ticket.get("地块编号", "")
        with store.edit("habitat_map"):
            for layer in store.rows("habitat_map"):
                if (layer.get("覆盖海域") == area
                        and layer.get("测线核验") == "正式核验"
                        and parcel in self._layer_parcels(layer)):
                    layer["status"] = "已发布"
                    layer["pending"] = False

    def _suspend_other_layers(self, ticket: dict) -> None:
        """另一个图层的冲突判读加挂待复查，图层转待更新。"""
        area, parcel = ticket.get("所属海域", ""), ticket.get("地块编号", "")
        ticket_no = ticket.get("异议编号", "")
        with store.edit("habitat_map"):
            for layer in store.rows("habitat_map"):
                if layer.get("覆盖海域") != area or parcel not in self._layer_parcels(layer):
                    continue
                if layer.get("测线核验") == "正式核验":
                    continue
                layer["status"] = "待更新"
                layer["pending"] = True
                mark = f"{parcel}判读待复查（{ticket_no}）"
                note = layer.get("备注说明", "")
                if mark not in note:
                    layer["备注说明"] = f"{note}｜{mark}" if note else mark

    def _dispatch_retest(self, ticket: dict) -> None:
        """向沉积组派复测请求：取样回到实际归属的图层所在海区。"""
        retest = ticket.get("复测单号", "")
        if not retest:
            return
        area, parcel = ticket.get("所属海域", ""), ticket.get("地块编号", "")
        owners = self._other_layers(area, parcel)
        owner = owners[0] if owners else None
        with store.edit("sediment_analysis"):
            rows = store.rows("sediment_analysis")
            if any(retest in row.get("备注说明", "") for row in rows):
                return  # 已派发，幂等
            rows.append({
                "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
                "status": "待分析",
                "pending": True,
                "abnormal": False,
                "采样站点": (owner or {}).get("覆盖海域", area),
                "采样深度": "0-10cm",
                "粒度组成": "待复测",
                "有机碳含量": "待测",
                "重金属指标": "待测",
                "分析人": "沉积组",
                "分析日期": "",
                "备注说明": (
                    f"复测单{retest}：{area}{parcel}地块底质复测，"
                    f"归属图层{(owner or {}).get('图层名称', '未标注')}，"
                    f"源自异议单{ticket.get('异议编号', '')}"
                ),
            })

    def cross_module_snapshot(self) -> dict:
        rows = store.rows(self.MODULE)
        return {
            "open_tickets": sum(1 for row in rows if row.get("status") in self.OPEN_STATUSES),
            "closed_tickets": sum(1 for row in rows if row.get("status") == "已办结"),
            "parcels": [f"{row.get('所属海域', '')}{row.get('地块编号', '')}" for row in rows],
        }
