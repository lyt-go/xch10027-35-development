"""栖息地制图领域服务：基于各调查数据绘制海底栖息地分布图。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.cross_module import CrossModule
from app.services.habitat_overlap import HabitatOverlapService, parcels_of, substrate_class
from app.store import store


class HabitatMapService(BaseModuleService):
    MODULE = "habitat_map"
    ENTITY = "栖息地图层"
    OPERATION_TERM = "提交图层"
    ACTION_HOLD = None
    LIST_FIELDS = ["图层名称", "覆盖海域", "底质类型", "植被分布", "地形特征", "制图人", "更新日期", "备注说明"]
    REQUIRED_FIELDS = ["图层名称", "覆盖海域", "底质类型"]
    STATUS_ORDER = ["待绘制", "已绘制", "已发布", "待更新"]
    ACTION_RULES = {"提交图层": "已绘制", "发布图层": "已发布", "更新图层": "待更新"}
    NEGATIVE_ACTIONS = []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        items, total = super().list_entries(filters=filters, keyword=keyword, status=status, page=page, size=size)
        tickets = store.rows("habitat_overlap")
        for item in items:
            area = item.get("覆盖海域", "")
            plankton = [r for r in store.rows("plankton_survey") if area in r.get("调查站点", "")]
            benthos = [r for r in store.rows("benthos_survey") if area in r.get("调查站点", "")]
            sediment = [r for r in store.rows("sediment_analysis") if area in r.get("采样站点", "")]
            item["_link_plankton"] = len(plankton)
            item["_link_benthos"] = len(benthos)
            item["_link_sediment"] = len(sediment)
            item["_link_overlap"] = len([
                t for t in tickets
                if t.get("所属海域") == area
                and t.get("status") in HabitatOverlapService.OPEN_STATUSES
            ])
            item["_survey_basis"] = "充足" if len(plankton) + len(benthos) + len(sediment) > 3 else "数据不足"
        return items, total

    def _run_action(self, entry_id: int, action: str):
        if action == "发布图层":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            refused = self._publish_hold(entry)
            if refused:
                return None, refused
        return super()._run_action(entry_id, action)

    def _publish_hold(self, entry: dict) -> str | None:
        """发布规程：正式核验过的旧测线可直接发布；其余图层须先办结重叠异议，
        且相交地块同轮只有一份可发布的底质结论。"""
        if entry.get("测线核验") == "正式核验":
            return None
        area = entry.get("覆盖海域", "")
        parcels = set(parcels_of(f"{entry.get('覆盖地块', '')}{entry.get('备注说明', '')}"))
        name = entry.get("图层名称", "")
        for ticket in store.rows("habitat_overlap"):
            if ticket.get("所属海域") != area:
                continue
            if ticket.get("地块编号") not in parcels and name not in ticket.get("涉及图层", ""):
                continue
            if ticket.get("status") in HabitatOverlapService.OPEN_STATUSES:
                return (
                    f"地块{ticket.get('地块编号')}存在未办结的栖息地异议单"
                    f"{ticket.get('异议编号')}，请先在重叠图办理"
                )
            conclusion = ticket.get("本轮结论", "")
            if conclusion and substrate_class(entry.get("底质类型", "")) != substrate_class(conclusion):
                return (
                    f"地块{ticket.get('地块编号')}本轮结论为{conclusion}，"
                    "同轮只有一份可发布的底质结论，请先更新图层或在重叠图开启新一轮"
                )
        return None

    def cross_module_snapshot(self) -> dict:
        return CrossModule.habitat_overview(store)
