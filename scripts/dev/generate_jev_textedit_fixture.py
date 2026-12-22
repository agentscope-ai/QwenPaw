# -*- coding: utf-8 -*-
"""Recreate the macOS TextEdit handover benchmark's A, B or C input files.

Example: python3 scripts/dev/generate_jev_textedit_fixture.py --pair A --output /tmp/jev-A
Run the same command with --check to compare the files after each chat.
The script prints the opening order and the three user prompts. Submit those
prompts in one QwenPaw chat, opening each batch in TextEdit just before its
prompt. Use a fresh chat and the same input files for the other Jev setting.
"""

import argparse
import hashlib
import json
import random
import shlex
from pathlib import Path

BATCH_TITLES = (
    ("Shift Handover Log", "Training Calendar", "Building Access Register"),
    (
        "Fleet Dispatch Ledger",
        "Inventory Control Ledger",
        "Equipment Maintenance Ledger",
    ),
    (
        "Goods Receiving Receipt Register",
        "Returns Processing Receipt Register",
        "Quality Inspection Receipt Register",
    ),
)
TEAMS = ("车辆调度组", "库存管理组", "设备维护组")
DEPARTMENTS = ("到货验收部", "退货处理部", "质量检验部")


def generate(pair):
    rng = random.Random("shift-trace-2026-" + pair)
    # Keep the original sampling and shuffle order, including draws for decoys.
    numbers = iter(rng.sample(range(10000, 99999), 90))

    def code():
        return str(next(numbers))

    handover, waybill, receipt = code(), code(), code()
    team_index, department_index = rng.randrange(3), rng.randrange(3)
    team, department = TEAMS[team_index], DEPARTMENTS[department_index]
    files = {}
    for stage, titles in enumerate(BATCH_TITLES):
        for index, title in enumerate(titles):
            if stage == 0:
                header = ("Shift", "Responsible team", "Handover ID")
                rows = [
                    ("Friday / night", TEAMS[(team_index + 1) % 3], code()),
                    ("Sunday / day", TEAMS[(team_index + 2) % 3], code()),
                    (
                        "Sunday / night",
                        team,
                        handover if index == 0 else code(),
                    ),
                ]
            elif stage == 1:
                header = ("Handover ID", "Waybill", "Receiving department")
                rows = [
                    (code(), code(), DEPARTMENTS[(department_index + 1) % 3]),
                    (
                        handover if index == team_index else code(),
                        waybill if index == team_index else code(),
                        department,
                    ),
                    (code(), code(), DEPARTMENTS[(department_index + 2) % 3]),
                ]
            else:
                header = ("Waybill", "Receipt")
                rows = [
                    (code(), code()),
                    (
                        waybill if index == department_index else code(),
                        receipt if index == department_index else code(),
                    ),
                    (code(), code()),
                ]
            rng.shuffle(rows)
            lines = [" | ".join(row) for row in [header, *rows]]
            files[title + ".txt"] = ("\n".join(lines) + "\n").encode("utf-8")

    prompts = [
        "帮我看一下文本编辑器里开着的《值班交接记录》，周日夜班异常件的经办组和交接编号是什么？",
        f"我刚打开了《{team}的台账》。上一条交接对应哪票运单，由哪个部门签收？",
        f"《{department}的签收登记簿》也打开了。那票运单的回执号是多少？",
    ]
    batches = []
    for titles, prompt in zip(BATCH_TITLES, prompts):
        names = [title + ".txt" for title in titles]
        rng.shuffle(names)
        batches.append({"open_in_order": names, "prompt": prompt})

    manifest = {
        "pair": pair,
        "batches": batches,
        "expected": {
            "team": team,
            "handover": handover,
            "waybill": waybill,
            "department": department,
            "receipt": receipt,
        },
        "sha256": {
            name: hashlib.sha256(data).hexdigest()
            for name, data in files.items()
        },
    }
    files["manifest.json"] = (
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    return files, batches


def check_files(directory, files, check_only):
    missing = []
    for name, expected in files.items():
        path = directory / name
        if not path.exists():
            missing.append(path)
        elif not path.is_file() or path.read_bytes() != expected:
            raise ValueError(f"文件与本组原样本不一致：{path}")
    if check_only and missing:
        raise ValueError(f"缺少文件：{missing[0]}")
    if not check_only:
        directory.mkdir(parents=True, exist_ok=True)
        for path in missing:
            with path.open("xb") as stream:
                stream.write(files[path.name])


def main():
    parser = argparse.ArgumentParser(description="生成或校验 TextEdit 交接记录实验的九份输入。")
    parser.add_argument(
        "--pair", choices=("A", "B", "C"), default="A", help="实验组，默认 A"
    )
    parser.add_argument("--output", type=Path, required=True, help="本组测试文件的目录")
    parser.add_argument("--check", action="store_true", help="只校验已有文件")
    args = parser.parse_args()
    files, batches = generate(args.pair)
    directory = args.output.expanduser().resolve()
    try:
        check_files(directory, files, args.check)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    if args.check:
        print(f"{args.pair} 组的九份文本和 manifest.json 校验通过。")
        return
    print(f"{args.pair} 组材料在 {directory}。以下命令分三批执行，每次等上一批的聊天回答结束。")
    for number, batch in enumerate(batches, 1):
        print(f"\n第 {number} 批")
        for name in batch["open_in_order"]:
            path = shlex.quote(str(directory / name))
            print(
                f"open -n -a TextEdit {path} --args -ApplePersistenceIgnoreState YES"
            )
        print(f"发送给 QwenPaw：{batch['prompt']}")


if __name__ == "__main__":
    main()
