# 使用与方法说明

本说明配合 `SKILL.md`。脚本只读调用方整理好的 `bundle.json`，不连接数据库，也不补造缺失记录。

## 调用

```bash
python3 scripts/coverage.py --case-dir /input --output result.json
python3 scripts/coverage.py --input bundle.json --output result.json
```

优先使用 `--case-dir`。脚本目录与 `SKILL.md` 同级，运行时用该目录的实际路径，不要写死安装位置。输入输出都是 UTF-8 JSON。依赖只有 Python 3 标准库。

退出码：0 表示审计通过；1 表示结果已写出但审计未通过；2 表示输入不合法，输出为 `status=failed`。

## bundle.json

| 字段 | 要求 |
|---|---|
| `case_id` | 原样取自案例 |
| `reference_items` | 来自综述、指南、专家清单或参考文献图。空列表会失败 |
| `queries` | 实际执行过的查询。`phase` 为 `baseline` 或 `supplement` |
| `records` | 这些查询返回的记录，必须带已有 `query_id` |
| `index_checked_sources` | 只有案例确实提供了来源索引时才填写 |

参考条目至少含 `ref_id`、`title`。能从材料确认时再填 `doi`、`pmid`、`pmcid`、`year`、`first_author`、`abstract`、`keywords`、`origin`。`availability` 只用 `eligible`、`retracted`、`unavailable`、`identifier_conflict`。`import_state` 只用 `imported`、`not_imported`。`present_in_sources` 是该标识出现过的来源名；核对过但没有则填空列表；没核对就不要这个字段。

查询至少含 `query_id`、`text`、`field`、`source`、`phase`。`field` 用 `title`、`keywords`、`title_abstract` 或 `all`。有声明窗口时填 `year_start`、`year_end`。

记录至少含 `record_id`、`query_id`、`title`，以及材料里实际有的标识符、年份和作者。

## 输出口径

`coverage.baseline` 与 `coverage.after_supplement` 共用同一分母。`newly_covered` 是补检后新覆盖的参考条目数。`supplements[].counts_as_improvement` 仅在 `new_reference_hits` 非空时为真。

`hit_matrix` 覆盖冻结后的每条参考记录。`baseline_misses` 是基线未命中及后来被哪条补检查回。`residuals` 是补检后仍未命中的条目。`rejected_near_matches` 是题名相同但标识、年份或作者冲突、因此没有算作命中的记录。`extras_outside_reference` 是检索到但不在参考集里的记录，不进入分母。

## 自查

- 分母等于可检索参考条目数，不等于检索记录数。
- 每条非 `unattributed` 漏检都有 `query_id`、`field`、`source`、`evidence`。
- 同义词补检的 `marginal_gain` 为 0 时，遗漏数不得下降。
- `audit.ok` 为 false 时，先改 bundle 或承认 `partial`，不要改写覆盖率。

## 限制

脚本不会判断一篇文献是否应该进入系统综述。标识、索引或导入状态缺失时保持未知。中文按连续汉字串做包含判断，英文按长度不少于 4 的词做包含判断。
