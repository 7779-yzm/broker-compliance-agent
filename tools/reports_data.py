# -*- coding: utf-8 -*-
"""报送数据访问：模板与业务数据（按 tenant_id 隔离）。

真实部署中数据来自内部业务系统（MySQL / 数仓），此处以 data/reports.json 作为数据源适配器；
接口保持 get_dataset(tenant_id, report_type, variant)，替换为数据库查询即可。
"""

import json
import os

from config import DATA_DIR

_CACHE = {}


def _load():
    if "data" not in _CACHE:
        with open(os.path.join(DATA_DIR, "reports.json"), "r", encoding="utf-8") as fp:
            _CACHE["data"] = json.load(fp)
    return _CACHE["data"]


def templates():
    return _load()["templates"]


def get_template(report_type):
    return templates().get(report_type)


def list_templates():
    return [
        {"type": key, "name": value["name"], "target": value["target"], "format": value["format"]}
        for key, value in templates().items()
    ]


def list_datasets(tenant_id):
    return [
        {
            "dataset_id": item["dataset_id"],
            "report_type": item["report_type"],
            "variant": item["variant"],
            "variant_label": item.get("variant_label", item["variant"]),
            "period": item.get("period", ""),
        }
        for item in _load()["datasets"]
        if item["tenant_id"] == tenant_id
    ]


def get_dataset(tenant_id, report_type, variant="normal"):
    for item in _load()["datasets"]:
        if item["tenant_id"] == tenant_id and item["report_type"] == report_type and item["variant"] == variant:
            return item
    return None
