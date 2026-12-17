"""在独立训练机上准备本地 DPO 数据与参数，显式传入 --train 才启动训练。"""

import argparse
import json
import os
import subprocess
from pathlib import Path


def prepare(dataset: Path, model: Path, output: Path):
    if not (model / "config.json").is_file():
        raise ValueError("请指定已有模型的本地目录")
    rows = json.loads(dataset.read_text("utf-8-sig"))
    if not isinstance(rows, list) or not rows or len(rows) % 5:
        raise ValueError("需要调度后台按 4:4:2 导出的完整数据")
    for row in rows:
        if not row["conversations"] or row["chosen"] == row["rejected"]:
            raise ValueError("缺少有效偏好对")
        for k in ("chosen", "rejected"):
            dag = json.loads(row[k]["value"])
            if set(dag) != {"mode", "steps"} or len(dag["steps"]) > 6:
                raise ValueError("含有非调度计划的内容")
    output.mkdir(parents=True, exist_ok=False)
    info = {"sc_dispatch": {"file_name": "preference.json", "formatting": "sharegpt", "ranking": True, "columns": {"messages": "conversations", "chosen": "chosen", "rejected": "rejected"}}}
    config = dict(
        model_name_or_path=str(model.resolve()),
        trust_remote_code=False,
        stage="dpo",
        do_train=True,
        finetuning_type="lora",
        quantization_bit=4,
        lora_rank=16,
        lora_alpha=32,
        lora_dropout=0.05,
        lora_target="q_proj,k_proj,v_proj,o_proj,gate_proj,up_proj,down_proj",
        pref_beta=0.1,
        pref_loss="sigmoid",
        dataset="sc_dispatch",
        dataset_dir=str(output.resolve()),
        template="qwen",
        cutoff_len=4096,
        output_dir=str((output / "adapter").resolve()),
        per_device_train_batch_size=2,
        gradient_accumulation_steps=8,
        learning_rate=0.00005,
        num_train_epochs=2.0,
        lr_scheduler_type="cosine",
        warmup_ratio=0.1,
        bf16=True,
        logging_steps=10,
        save_strategy="epoch",
        report_to="none",
    )
    for filename, data in [("preference.json", rows), ("dataset_info.json", info), ("train.json", config)]:
        (output / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return output / "train.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dataset", "model", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--train", action="store_true", help="使用本机的 LLaMA-Factory 启动训练")
    args = parser.parse_args()
    path = prepare(args.dataset, args.model, args.output)
    if args.train:
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "WANDB_DISABLED": "true", "HF_HUB_DISABLE_TELEMETRY": "1"}
        subprocess.run(["llamafactory-cli", "train", str(path.resolve())], check=True, env=env)
    print("训练配置已写入", path)


if __name__ == "__main__":
    main()
