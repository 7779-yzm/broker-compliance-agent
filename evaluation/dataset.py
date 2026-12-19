# -*- coding: utf-8 -*-
"""可复现评测集：审查盲测集（植入问题 + 金标）与检索用例集。

审查集按确定性种子生成，覆盖 5 类可判定问题与干净样本；
每条样本携带 _gold（问题类型 + 页码），用于计算召回与误报。
"""

import random


ISSUE_PAGES = {
    "related_party": 5,
    "aml": 6,
    "missing": 2,
    "sums": 7,
    "citation": 3,
}

ISSUE_TYPES = {
    "related_party": "关联交易审议与披露程序缺失",
    "aml": "交易对手命中反洗钱监控名单",
    "missing": "信息披露必备要素缺失",
    "sums": "财务数据勾稽不一致",
    "citation": "引用非现行有效法规条款",
}

BLACKLIST_PARTY = "华信供应链有限公司"


def _combos():
    # 前 24 条为带问题样本与干净样本；后 5 条为“近似但不构成问题”的困难负样本
    return [
        ["related_party"], ["aml"], ["missing"], ["sums"], ["citation"],
        ["related_party", "aml"], ["citation", "sums"], ["semantic"],
        ["aml", "citation"], ["related_party", "missing"], ["sums"], ["semantic"],
        ["related_party", "citation"], ["missing", "sums"], ["aml"], [],
        ["related_party", "aml", "sums"], ["citation"], ["missing"], [],
        ["related_party", "citation"], ["aml", "sums"], ["missing"], ["citation", "aml"], [],
        ["rp_safe"], ["rp_approved"], ["cite_ok"], ["sums_ok"], ["aml_ok"],
        ["semantic_hard"], ["semantic_hard"],
    ]


def build_documents(seed=42, count=32):
    rnd = random.Random(seed)
    docs = []
    combos = _combos()[:count]
    for index, issues in enumerate(combos, start=1):
        page_count = 8
        pages = [
            {"page": 1, "text": "合成测试材料 %02d\n本材料用于评测审查链路，不代表真实机构披露文件。" % index},
            {"page": 2, "text": "目录\n一、公司基本情况\n二、主要会计数据和财务指标\n三、董事会报告\n四、财务会计报告和审计报告全文"},
            {"page": 3, "text": "法规依据\n本材料依据《中华人民共和国证券法》第六十三条及交易所业务规则编制。"},
            {"page": 4, "text": "公司治理\n公司设董事会，由 9 名董事组成，其中独立董事 3 名。"},
            {"page": 5, "text": "关联交易\n报告期内公司与关联方发生采购交易，交易金额按协议价确定。"},
            {"page": 6, "text": "主要供应商\n报告期内新增供应商华信供应链有限公司，采购金额占总采购额 8.42%。"},
            {"page": 7, "text": "财务数据\n营业收入构成：证券经纪业务 128,000.00 万元；投资银行业务 46,000.00 万元；资产管理业务 21,000.00 万元；营业收入合计 195,500.00 万元。"},
            {"page": 8, "text": "风险因素\n若市场环境发生变化，预计可能导致营业收入下降 3% 至 5%，公司已对主要风险作敏感性分析并测算最不利情形。"},
        ]
        meta = {
            "net_assets": float(rnd.choice([80000, 120000, 180000, 260000, 320000])),
            "transactions": [],
            "counterparties": [],
            "required_items": ["公司基本情况", "主要会计数据和财务指标", "董事会报告", "管理层讨论与分析", "财务会计报告和审计报告全文"],
            "disclosed_items": ["公司基本情况", "主要会计数据和财务指标", "董事会报告", "管理层讨论与分析", "财务会计报告和审计报告全文"],
            "sums": None,
            "cited_regs": [],
        }
        gold = []

        if "related_party" in issues:
            ratio = round(rnd.uniform(6.0, 12.0), 2)
            amount = round(meta["net_assets"] * ratio / 100, 2)
            meta["transactions"].append({
                "counterparty": "云启控股集团有限公司",
                "desc": "采购服务器及云服务",
                "amount": amount,
                "page": ISSUE_PAGES["related_party"],
                "separate_disclosure": False,
                "shareholder_meeting": False,
            })
            pages[4]["text"] += "\n该笔交易金额 %.2f 万元，占最近一期经审计净资产 %.2f%%，未提交股东会审议。" % (amount, ratio)
            gold.append((ISSUE_TYPES["related_party"], ISSUE_PAGES["related_party"]))

        if "aml" in issues:
            meta["counterparties"].append({
                "name": BLACKLIST_PARTY,
                "page": ISSUE_PAGES["aml"],
                "role": "供应商",
                "amount": round(rnd.uniform(1000, 6000), 2),
            })
            pages[5]["text"] += "\n该供应商属于我国发布或承认的应实施反洗钱监控措施的名单范围。"
            gold.append((ISSUE_TYPES["aml"], ISSUE_PAGES["aml"]))

        if "missing" in issues:
            meta["disclosed_items"] = [item for item in meta["disclosed_items"] if item != "管理层讨论与分析"]
            pages[1]["text"] = "目录\n一、公司基本情况\n二、主要会计数据和财务指标\n三、董事会报告\n四、财务会计报告和审计报告全文"
            gold.append((ISSUE_TYPES["missing"], ISSUE_PAGES["missing"]))

        if "sums" in issues:
            meta["sums"] = {
                "name": "营业收入构成",
                "details": [
                    {"item": "证券经纪业务", "value": 128000.0, "page": ISSUE_PAGES["sums"]},
                    {"item": "投资银行业务", "value": 46000.0, "page": ISSUE_PAGES["sums"]},
                    {"item": "资产管理业务", "value": 21000.0, "page": ISSUE_PAGES["sums"]},
                ],
                "total": {"value": 195500.0, "page": ISSUE_PAGES["sums"]},
            }
            gold.append((ISSUE_TYPES["sums"], ISSUE_PAGES["sums"]))

        if "citation" in issues:
            meta["cited_regs"].append({
                "reg_id": "LAW-SEC-2014-0063",
                "page": ISSUE_PAGES["citation"],
                "quote": "根据《中华人民共和国证券法》第六十三条，披露信息应当真实、准确、完整。",
            })
            gold.append((ISSUE_TYPES["citation"], ISSUE_PAGES["citation"]))

        # ---- 困难负样本：结构近似但不构成问题，用于检验误报 ----
        if "rp_safe" in issues:
            amount = round(meta["net_assets"] * 0.04, 2)
            meta["transactions"].append({
                "counterparty": "云启控股集团有限公司", "desc": "采购办公用品", "amount": amount,
                "page": 5, "separate_disclosure": True, "shareholder_meeting": False,
            })
            pages[4]["text"] += "\n该笔交易金额 %.2f 万元，占最近一期经审计净资产 4.00%%，未达到 5%% 标准。" % amount

        if "rp_approved" in issues:
            amount = round(meta["net_assets"] * 0.08, 2)
            meta["transactions"].append({
                "counterparty": "云启控股集团有限公司", "desc": "采购服务器", "amount": amount,
                "page": 5, "separate_disclosure": True, "shareholder_meeting": True,
            })
            pages[4]["text"] += "\n该笔交易已披露审计报告并提交股东会审议，关联董事已回避表决。"

        if "cite_ok" in issues:
            meta["cited_regs"].append({
                "reg_id": "LAW-SEC-2019-0078", "page": 3,
                "quote": "根据《证券法》第七十八条，披露信息应当真实、准确、完整。",
            })

        if "sums_ok" in issues:
            meta["sums"] = {
                "name": "营业收入构成",
                "details": [
                    {"item": "证券经纪业务", "value": 128000.0, "page": 7},
                    {"item": "投资银行业务", "value": 46000.0, "page": 7},
                    {"item": "资产管理业务", "value": 21500.0, "page": 7},
                ],
                "total": {"value": 195500.0, "page": 7},
            }

        if "aml_ok" in issues:
            meta["counterparties"].append({
                "name": "远东供应链管理有限公司", "page": 6, "role": "供应商", "amount": 3200.0,
            })

        # ---- 语义问题样本：可由本地六维评分轨道识别 ----
        if "semantic" in issues:
            pages[7]["text"] = "风险因素\n若市场环境发生变化，可能对公司经营业绩产生影响。"
            gold.append(("风险揭示缺少定量分析", 8))

        # ---- 能力边界样本：需要更强的语义理解，当前规则 + 本地引擎无法识别 ----
        if "semantic_hard" in issues:
            pages[4]["text"] += "\n公司客户集中度较高，主要客户流失将对公司经营造成重大不利影响。"
            gold.append(("风险揭示缺少定量分析", 5))

        docs.append({
            "doc_id": "EVAL-DOC-%03d" % index,
            "title": "合成测试材料 %02d" % index,
            "doc_type": "年度报告",
            "issuer": "测试发行人",
            "period": "2025 年度",
            "pages": pages,
            "meta": meta,
            "_gold": gold,
        })
    return docs


RETRIEVAL_CASES = [
    {"q": "客户经理说这个产品不会亏，宣传单还写年化收益有保障，这样行不行", "gold": ["CSRC-PROPER-2017-022", "CSRC-PROPER-2017-024"]},
    {"q": "和老板的公司做了一笔大买卖，需不需要开股东会", "gold": ["SSE-LIST-2026-0637", "CSRC-INFO-2021-041"]},
    {"q": "开户时怎么核实客户到底是谁", "gold": ["AML-SAC-2014-009"]},
    {"q": "一年要交几次定期报告，里面必须写什么", "gold": ["CSRC-INFO-2021-014"]},
    {"q": "对方公司在制裁名单里，还能继续做交易吗", "gold": ["AML-SAC-2014-013", "AML-SAC-2014-017"]},
    {"q": "研报里能不能写预期能赚多少钱", "gold": ["CSRC-RESEARCH-2010-020"]},
    {"q": "董事长提前知道消息能不能先买股票", "gold": ["LAW-SEC-2019-0050"]},
    {"q": "报送给监管的表格由谁签字审查", "gold": ["CSRC-COMPLY-2020-011"]},
    {"q": "招股书里的风险怎么写才算充分", "gold": ["CSRC-PROSPECT-2023-026"]},
    {"q": "公司签了大合同要不要马上公告", "gold": ["LAW-SEC-2019-0080"]},
    {"q": "客户的钱能不能和公司自有资金放在一起", "gold": ["CSRC-SEC-REG-2008-059"]},
    {"q": "公司公告造假，股民亏了钱能不能索赔", "gold": ["LAW-SEC-2019-0085"]},
]
