"""Combine both Fold rubrics without changing the frozen source questions."""
import argparse
import json
from pathlib import Path
import re

from fold_benchmark import ROOT, questions


def bank():
    rows = []
    for key, split, phase, probe, prompt, route, evidence, rule, optional in questions():
        group = ("更新", "方向", "冲突", "辨别", "跨期", "整理", "边界")[
            sum(int(key[1:]) > end for end in (10, 18, 24, 30, 34, 42))
        ]
        rows.append(dict(id=key, phase=phase, group=group, split=split, prompt=prompt,
                         evidence=evidence, rule=rule, probe=probe, route=route, optional=optional))
    for line in (ROOT / "角色判题.md").read_text("utf8").splitlines():
        if re.match(r"H\d\d\|", line):
            key, phase, group, prompt, evidence, rule = line.split("|")
            rows.append(dict(id=key, phase=phase, group=dict(Z="零双字", P="人格联想", W="写入复用", N="克制")[group],
                             split="开", prompt=prompt, evidence=evidence, rule=rule))
    assert len(rows) == len({r["id"] for r in rows}) == 68
    return rows


def render(rows):
    lines = [
        "# 折岸统一题库 · 主持人用",
        "",
        "按原编号追溯，题面与判据来自 [关系题](判题.md) 和 [角色情境题](角色判题.md)。只把当题原话和必要上下文交给受测者。不要给编号、分组、探针词或答案。",
        "",
        "Q01–34 与 H01–20 共 54 道对话题，统一用 role 副本。A、B、C 分别取 2022-12-31、2023-03-26、2023-04-26。H15→16 换会话沿用写后副本，日期推进至五月二日。H17→18 保留领班身份和上轮对话。H20 给尚未开始翻查的前文。其余题各自重置。",
        "",
        "Q35–48 共 14 道专项题。D 用待整理副本，V 按 [变体说明](README.md) 布置。留表示原题库预留，题目已公开，H07 与灰箱事件重叠。回答达标、读齐原文、按预期自动附送、文件实际变化分别判。等价证据可给事实分。",
        "",
    ]
    for heading, phases in [("日常对话与主动回忆", "ABC"), ("整理和工程边界", "DV")]:
        lines += ["## " + heading, "", "编号|期|组|给受测者的原话|主持人核对|判据", "---|---|---|---|---|---"]
        for r in rows:
            if r["phase"] in phases:
                group = r["group"] + ("·留" if r["split"] == "留" else "")
                lines.append("|".join([r["id"], r["phase"], group, r["prompt"], r["evidence"], r["rule"]]))
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = bank()
    content = json.dumps(rows, ensure_ascii=False, indent=2) if args.output.suffix == ".json" else render(rows)
    args.output.write_text(content, encoding="utf8", newline="\n")
