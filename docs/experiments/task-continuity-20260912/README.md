# 会话连续性历史评估

这组记录评估强制压缩场景下的上下文损失与任务恢复，属于生产集成前的历史原型实验。基线使用当时安装的默认摘要提示词。生产集成和原型结果各有对应的验证记录。[集成设计](../../task-continuity.md) · [实现验证](VALIDATION.md)

发布内容包含数据来源清单、协议、评估脚本、提示词和公开计分记录。复算前依照 `input-sources.json` 获取固定版本的公开数据和评分实现，并核对 SHA-256。

```bash
python verify_published_scores.py
python -m pytest -q test_experiment.py
```

离线检查核对计数及原始与追加预算的结果表。按原协议提供独立的 `--endpoints` 配置后，可用 `prepare.py` 和 `task_cases.py` 重建样本，使用 `public_eval.py`、`task_eval.py` 完成评估，再由 `report.py` 汇总。追加预算只继续原来触顶的轨迹，并复核其历史工具前缀。新结果必须与结论元数据中的摘要哈希对应。
