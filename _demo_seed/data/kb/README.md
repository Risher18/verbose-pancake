# 深解知识库（data/kb）

理解层 Agent 的检索对象。它回答的不是"这条通知说了什么"，而是"这件事在现实里怎么做成"。

## 四类条目（对应图1 的检索顺序）

| kind | 就是图1 里的 | 回答什么 | 必须有 |
|---|---|---|---|
| `rule` | 详细规则解析 | 这条硬门槛在现实中怎么核验、边界在哪 | `quote`（通知原文逐字）+ `check` + `edge` |
| `case` | 成功案例 | 做成的人长什么样、凭什么、当时还差什么 | `text` + `evidence_level` |
| `flow` | 经验行动流 | 先做什么后做什么、什么时间点做什么 | `steps[]`（when / do / artifact） |
| `challenge` | 共性挑战 | 最常见的死法、看到什么信号要警觉、怎么绕开 | `signal` + `avoid` |
| `analog` | 查找类似 | 没有同类案例时，用共性行为 / 共性规则 / 共性挑战搭桥 | `bridge_from` + `why` + 三张共性清单 |

前四类有就直接用；一类都没有，才走 `analog`——这是图1 里"若没有 → 查找类似"。

## 文件格式

一个事件一个文件：`data/kb/events/<event_key>.json`。

```json
{
  "event": "scholarship",
  "name": "奖学金评定",
  "notice_ids": ["n5"],
  "provenance": "规则以 n5 原文为准；案例与行动流为公开经验整理的演示样例，非本校统计",
  "requires": [
    {"field": "rank", "label": "综合测评排名", "need": "前 30%", "need_value": 30}
  ],
  "entries": [
    {"id": "kb-sch-rule-01", "kind": "rule", "covers": ["eligibility"],
     "title": "…", "quote": "上一学年无挂科记录", "text": "…", "check": "…", "edge": "…"}
  ]
}
```

- `covers`：这条条目能补上六个问句里的哪几个，取值 `what` / `eligibility` / `materials` / `sequence` / `timing` / `pitfalls`。Agent 的"证据够不够"就数这个覆盖度。
- `requires`：这件事真正要看定位表里的哪些字段。**定位连系与"补哪条定位最划算"全靠它**，不许写 `requires` 之外的自由发挥。
  - `field` 只能取 `link.py` 里登记过的字段（`rank` / `no_fail` / `course_set` / `team` / `proof` / `cet` / `project` / `leader` / `goal` / `advisor`）；登记表里没有的，说明定位表缺这一类，会被列成"建议补进定位表"。
- 每个 `rule` 的 `quote` 必须是通知原文的逐字子串，构建期会逐字校验；对不上直接构建失败。
- `id` 以 `kb-` 开头，事件内唯一，全局唯一。

## 诚实边界（写在页面上，也写在答辩口径里）

这是**演示知识库**：规则解读逐字锚在通知原文上，案例与行动流是公开经验整理，**不是本校统计，也没有真人样本**。页面上每条都标了来源等级，`case` 一律带 `evidence_level`。

不许写：具体人名、虚构获奖名单、"我们访谈了 N 位同学"这类没有记录的说法。要写"典型路径"，不写"某人去年如何"。

## 校验

```bash
python understand.py --check-kb     # 只校验知识库，不调模型
```
