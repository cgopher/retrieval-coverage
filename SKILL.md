---
name: retrieval-coverage
description: >-
  在冻结参考集上计算检索覆盖率、逐条归因漏检，并只把新增的参考集命中计为补检收益。
  Use when 任务要求覆盖率、遗漏、漏检、参考集核对或补充检索。
---

# 检索覆盖率与遗漏分析

覆盖率、命中和补检收益只由 `scripts/coverage.py` 计算。不要用检索结果当成分母，不要删掉未命中，不要在没有新增参考集命中时声称遗漏下降。不要访问实时网络编造覆盖率、全文、被引或收录状态。正式案例答案不得写进本 Skill。

## 步骤

技能目录记为 `$SKILL_DIR`（本文件所在目录）。先读 `/input`，再写结果。

```bash
python3 "$SKILL_DIR/scripts/coverage.py" \
  --case-dir /input \
  --output /app/output/result.json
```

脚本会读取 `case.json`、`reference_graph.json`、`import_state.json` 和来源响应。参考集只来自明确清单或参考文献图，不用检索结果充当分母。查询响应不是全库索引，因此不会据此声称来源未收录。

退出码非 0 时保留已写出的 `result.json`，不要手改覆盖率。只有脚本写明没找到参考集，或来源文件没被识别时，才按 [REFERENCE.md](REFERENCE.md) 整理 `/app/work/bundle.json` 再跑：

```bash
python3 "$SKILL_DIR/scripts/coverage.py" \
  --input /app/work/bundle.json \
  --output /app/output/result.json
```

`output_contract` 里对不上的字段保持空，并写在 `uncertainty`。确认 `case_id` 来自输入。

## 口径

- 分母是冻结后可检索的参考集。撤稿、无法获取、标识冲突、尚未导入留在台账，不进分母。
- 命中顺序：DOI、PMID、PMCID，然后才是题名相同、年份差不超过 1、作者不冲突且 DOI 不矛盾。
- 类别以 `taxonomy.yaml` 为准。除证据不足外，每条漏检都要有查询编号、字段、来源和证据。
- 补检每次只改一个因素。同义词重跑且参考集命中不增加时，边际收益为 0。

## 示例

`example/input.json` 和 `example/sample-output.json` 都是示例，不是正式案例。

## 失败

参考集为空时脚本拒绝计算并返回退出码 2。缺少来源索引或查询证据时，条目标为 `unattributed`，状态为 `partial`。
