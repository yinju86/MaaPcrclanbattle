"""生成 MaaFramework pipeline。

原为 scriptgeneration.py（开关SET模式）与 specialgenerat.py（单次UB模式）两个文件，
各自用 f-string 拼一整套几乎相同的 JSON，且都存在各自一份的偏移解码与写盘逻辑。
现合并于此：

- 两种模式共用 _split_offset / _entry_nodes / _finish_node / _save_and_register
- 拼装方式由「拼 f-string 再 json.loads」改为直接构造 dict，去掉了原先依赖
  replace('True','true')、replace('\\n','') 以及末尾字符串替换补尾节点的做法

注：坐标 / 延时 / 阈值等数值均沿用原实现中的字面值，未做提取或改名。
"""

import copy
import json
import os
import re
from pathlib import Path


# ================================================================ 余刀剩余时间
# 原生轴（开关SET / 单次UB）的「余刀剩余时间」默认 130，即 1:30 完整轴。
# 补刀时填 21~130（也可以是 1:10 / 0:56 这种 M:SS 写法），工具会把轴上的
# 时间点整体平移对齐：剩余时间越短，时间点越早。
#
# 生成脚本时把原始完整轴写进 interface.json 对应 task 的 axis_meta 字段；
# 派发时按输入值重建一份节点覆盖（MaaFramework Resource.override_pipeline），
# 这样同一份脚本不用重新生成就能按不同剩余时间跑。
DEFAULT_REMAINING = 130
_META_KEY = "axis_meta"


def normalize_remaining(value):
    """把用户输入规范成 21~130 的数字码（130=1:30、110=1:10、56=0:56）。

    兼容直接填数字、填 1:10 这种 M:SS；非法输入抛 ValueError。
    """
    text = str(value).strip().replace("：", ":")
    if not text:
        raise ValueError("余刀剩余时间不能为空（默认 130）")
    if ":" in text:
        minute, _, second = text.partition(":")
        if not minute.strip().isdigit() or not second.strip().isdigit():
            raise ValueError(f"余刀剩余时间「{value}」无法识别（应为 21~130 或 M:SS）")
        total = int(minute) * 60 + int(second)
        code = total + 40 if total >= 60 else total
    else:
        if not text.isdigit():
            raise ValueError(f"余刀剩余时间「{value}」无法识别（应为 21~130 或 M:SS）")
        code = int(text)
    if not 21 <= code <= 130:
        raise ValueError("余刀剩余时间应在 21~130 之间（如 130=1:30，56=0:56）")
    return code


def remaining_to_seconds(value):
    """数字码 -> 秒数：1xx 表示 1:xx，其余就是秒数本身。"""
    code = int(value)
    return code - 40 if code >= 100 else code


def remaining_from_seconds(seconds):
    """秒数 -> 数字码：>=60 秒写成 1xx（如 90 -> 130）。"""
    seconds = int(seconds)
    return seconds + 40 if seconds >= 60 else seconds


def describe_remaining(value):
    code = normalize_remaining(value)
    seconds = remaining_to_seconds(code)
    return f"{code}（{seconds // 60}:{seconds % 60:02d}）"


def _time_to_code(value):
    """三位时间码（124 / 058）或 M:SS -> 三位时间码。"""
    text = str(value).strip().replace("：", ":")
    if ":" in text:
        minute, _, second = text.partition(":")
        if not minute.strip().isdigit() or not second.strip().isdigit():
            raise ValueError(f"时间「{value}」无法识别")
        return _seconds_to_code(int(minute) * 60 + int(second))
    if not text.isdigit():
        raise ValueError(f"时间「{value}」无法识别")
    return text.zfill(3)


def _code_to_seconds(code):
    number = int(str(code).strip())
    return number - 40 if number >= 100 else number


def _colon_to_seconds(text):
    minute, _, second = str(text).strip().partition(":")
    return int(minute) * 60 + int(second)


def _seconds_to_code(seconds):
    seconds = int(seconds)
    if seconds <= 59:
        return f"{seconds:03d}"
    return str(seconds + 40)


def _seconds_to_colon(seconds):
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}"


def shift_set_content(rows, td, remaining, base_remaining=DEFAULT_REMAINING):
    """按余刀剩余时间平移 SET 行，返回 (新行, 新延时表)。

    rows: [(三位时间码, 时点, 6 位状态), ...]
    td:   {原行号: 延时秒}，跳过行后键会重映射到新行号。
    """
    delta = (remaining_to_seconds(base_remaining)
             - remaining_to_seconds(normalize_remaining(remaining)))
    if delta == 0:
        return list(rows), dict(td or {})
    out_rows = []
    out_td = {}
    for index, row in enumerate(rows):
        time_code = _time_to_code(row[0])
        adjusted = _code_to_seconds(time_code) - delta
        if adjusted < 1:
            continue
        if index in (td or {}):
            out_td[len(out_rows)] = td[index]
        out_rows.append((_seconds_to_code(adjusted), str(row[1]), list(row[2])))
    return out_rows, out_td


def shift_ub_inst(stepfile, remaining, base_remaining=DEFAULT_REMAINING):
    """按余刀剩余时间平移单次UB指令串里的 s 倒计时，跳过平移后 <1 秒的等待。"""
    delta = (remaining_to_seconds(base_remaining)
             - remaining_to_seconds(normalize_remaining(remaining)))
    if delta == 0:
        return str(stepfile)
    parts = []
    for kind, value in parse_ub_steps(stepfile):
        if kind == "click":
            parts.append(str(value))
        elif kind == "auto":
            parts.append(f"a{value}")
        elif kind == "delay":
            parts.append(f"d{value}")
        elif kind == "wait":
            adjusted = _colon_to_seconds(value) - delta
            if adjusted < 1:
                continue
            parts.append(f"s{adjusted // 60}{adjusted % 60:02d}")
        elif kind == "frame":
            parts.append("k")
    return "".join(parts)


def make_set_meta(rows, td, remaining):
    """生成开关SET脚本时写进 interface.json 的原始轴信息。"""
    items = []
    for index, row in enumerate(rows):
        delay = float((td or {}).get(index, 0.015))
        items.append({
            "time": _time_to_code(row[0]),
            "tp": str(row[1]),
            "state": [bool(bit) for bit in row[2]],
            "delay": delay,
        })
    return {
        "kind": "set",
        "base_remaining": DEFAULT_REMAINING,
        "generated_remaining": normalize_remaining(remaining),
        "rows": items,
    }


def make_ub_meta(stepfile, namelist, remaining, speed=200):
    """生成单次UB脚本时写进 interface.json 的原始轴信息。"""
    return {
        "kind": "ub",
        "base_remaining": DEFAULT_REMAINING,
        "generated_remaining": normalize_remaining(remaining),
        "stepfile": str(stepfile),
        "namelist": [str(name) for name in namelist],
        "speed": int(speed),
    }


def _meta_from_set_steps(stepfile):
    """没有显式 meta 时，从 build_set_steps 的输出还原原始 SET 行。"""
    rows = []
    current = [False] * 6
    for time_text, time_point, diff, delay in stepfile:
        current = [bool(bit) ^ bool(prev) for bit, prev in zip(diff, current)]
        rows.append({
            "time": _time_to_code(time_text),
            "tp": str(time_point),
            "state": list(current),
            "delay": float(delay),
        })
    return {
        "kind": "set",
        "base_remaining": DEFAULT_REMAINING,
        "generated_remaining": DEFAULT_REMAINING,
        "rows": rows,
    }


def _split_offset(stepname):
    """解析轴名前 5 位的 UB 偏移标记。

    返回 (去掉标记后的轴名, 五个号位的 UB 亮条 x 坐标)。
    """
    offsetX = [0, 0, 0, 0, 0]
    if len(stepname) >= 5 and stepname[:5].isdigit():
        for i in range(5):
            digit = int(stepname[i])
            result = digit * 10
            if result > 60:
                result -= 100
            offsetX[i] = result
        stepname = stepname[5:]
    ubflag = [310 + offsetX[0], 470 + offsetX[1], 630 + offsetX[2],
              790 + offsetX[3], 950 + offsetX[4]]
    return stepname, ubflag


def _entry_nodes(stepname, first_node, start_tip=None):
    """开场节点：entry / start / start0 / start2 / fh / autoc / ljfdc / ljfd / autoo。

    first_node: ljfdc / ljfd 之后跳转的第一个节点名
                SET 模式为 {stepname}tc_0，单次UB 模式为 {stepname}0
    start_tip : 单次UB 模式在 start 节点额外给出提示，SET 模式为 None

    entry 依次尝试 start / start0 / fh 三条入口，fh 为补充入口：
    命中 fh.png 时点击后同样汇入 start2 的去向（autoc / autoo）。
    """
    nodes = {}
    start2_next = [f"{stepname}autoc", f"{stepname}autoo"]

    nodes[f"{stepname}entry"] = {
        "next": [f"{stepname}start", f"{stepname}start0", f"{stepname}fh"],
    }

    start = {
        "recognition": "TemplateMatch",
        "threshold": [0.9],
        "template": ["start.png"],
    }
    if start_tip:
        start["focus"] = True
        start["focus_tip"] = start_tip
    start["action"] = "Click"
    start["next"] = [f"{stepname}start0"]
    nodes[f"{stepname}start"] = start

    nodes[f"{stepname}start0"] = {
        "recognition": "TemplateMatch",
        "threshold": [0.9],
        "template": ["start0.png"],
        "action": "Click",
        "pre_delay": 100,
        "post_delay": 15,
        "rate_limit": 30,
        "timeout": 500000,
        "next": [f"{stepname}start2", f"{stepname}autoc", f"{stepname}autoo"],
    }

    nodes[f"{stepname}start2"] = {
        "recognition": "TemplateMatch",
        "threshold": [0.9],
        "template": ["start2.png"],
        "action": "Click",
        "pre_delay": 100,
        "post_delay": 15,
        "rate_limit": 30,
        "timeout": 500000,
        "next": start2_next,
    }

    nodes[f"{stepname}fh"] = {
        "recognition": "TemplateMatch",
        "threshold": [0.9],
        "template": ["fh.png"],
        "action": "Click",
        "next": start2_next,
    }

    nodes[f"{stepname}autoc"] = {
        "recognition": "TemplateMatch",
        "template": ["auto.png"],
        "roi": [1170, 510, 100, 100],
        "threshold": [0.9],
        "action": "Click",
        "pre_delay": 800,
        "post_delay": 15,
        "rate_limit": 30,
        "next": [f"{stepname}ljfdc", f"{stepname}ljfd"],
    }

    nodes[f"{stepname}ljfdc"] = {
        "recognition": "TemplateMatch",
        "template": ["ljfd.png"],
        "threshold": [0.9],
        "action": "Click",
        "pre_delay": 800,
        "post_delay": 15,
        "rate_limit": 30,
        "next": [first_node],
    }

    nodes[f"{stepname}ljfd"] = {
        "recognition": "TemplateMatch",
        "template": ["ljfdo.png"],
        "threshold": [0.9],
        "action": "DoNothing",
        "pre_delay": 20,
        "post_delay": 15,
        "rate_limit": 30,
        "next": [first_node],
    }

    nodes[f"{stepname}autoo"] = {
        "recognition": "TemplateMatch",
        "template": ["autoo.png"],
        "roi": [1170, 510, 100, 100],
        "threshold": [0.85],
        "action": "DoNothing",
        "pre_delay": 15,
        "post_delay": 15,
        "rate_limit": 30,
        "next": [f"{stepname}ljfdc", f"{stepname}ljfd"],
    }

    return nodes


def _finish_node(expected):
    """收尾节点：等待倒计时走到 expected 后点击退出。

    action 沿用原实现的小写 "click"。
    """
    return {
        "recognition": "OCR",
        "roi": [1075, 20, 48, 27],
        "expected": [expected],
        "pre_delay": 15,
        "rate_limit": 30,
        "timeout": 20000,
        "next": [],
        "action": "click",
        "target": [1170, 22, 55, 24],
    }


def register_task(stepname, meta=None):
    """把轴名登记进 interface.json 的 task 列表（幂等）。返回是否新写入。

    meta（余刀剩余时间的原始轴信息）写在 task 的 axis_meta 字段里，
    已有同名 task 时也会顺手更新。
    """
    try:
        with open('interface.json', 'r', encoding='utf-8') as json_file:
            interface_data = json.load(json_file)
    except Exception:                                  # noqa: BLE001
        return False

    tasks = interface_data.setdefault('task', [])
    for task in tasks:
        if task.get('name') == stepname:
            if meta is not None:
                task[_META_KEY] = meta
                with open('interface.json', 'w', encoding='utf-8') as json_file:
                    json.dump(interface_data, json_file, indent=4, ensure_ascii=False)
            return False

    entry = {
        "name": f"{stepname}",
        "entry": f"{stepname}entry",
    }
    if meta is not None:
        entry[_META_KEY] = meta
    tasks.append(entry)
    with open('interface.json', 'w', encoding='utf-8') as json_file:
        json.dump(interface_data, json_file, indent=4, ensure_ascii=False)
    return True


def _normalize_focus(nodes):
    """把旧的 ``focus: true`` + ``focus_tip`` 转成 MaaFramework 的 focus 协议。

    MaaFramework 的 node.focus 是事件表（如 ``Node.Recognition.Succeeded``），
    不识别 focus_tip；不转换的话节点提示会被框架直接丢掉。
    """
    for node in nodes.values():
        if not isinstance(node, dict) or "focus_tip" not in node:
            continue
        tip = node.pop("focus_tip")
        if isinstance(tip, (list, tuple)):
            text = " / ".join(str(x).strip() for x in tip if str(x).strip())
        else:
            text = str(tip).strip()
        if node.get("focus") is True or "focus" not in node:
            if text:
                node["focus"] = {"Node.Recognition.Succeeded": text}
            else:
                node.pop("focus", None)


def _save_and_register(stepname, nodes, meta=None):
    """写 resource/pipeline/{stepname}.json，并向 interface.json 注册同名 task。

    返回写出的文件路径（命令行接口用它回报结果）。
    """
    _normalize_focus(nodes)
    os.makedirs('resource/pipeline', exist_ok=True)
    script_path = Path(f'resource/pipeline/{stepname}.json')
    with open(script_path, 'w', encoding='utf-8') as json_file:
        json.dump(nodes, json_file, indent=4, ensure_ascii=False)

    register_task(stepname, meta=meta)

    return script_path


def restore_status(stepfile):
    """根据stepfile还原原始status列表，输出O/X字符串"""
    result = []
    current_status = [False] * 6  # 初始状态全为False

    for _, _, status_diff, _ in stepfile:
        # 第一行直接使用status_diff作为状态
        if not result:
            result.append(status_diff)
            current_status = list(status_diff)
        else:
            # 根据status_diff更新current_status
            for i in range(len(current_status)):
                if status_diff[i]:
                    current_status[i] = not current_status[i]
            result.append(list(current_status))

    # 将布尔值列表转换为O/X字符串，在第5位后添加' auto'
    return [''.join('O' if x else 'X' for x in status[:5]) + ' auto' + ('开' if status[5] else '关') for status in result]


def build_set_steps(content, td=None):
    """把「(时间, 时点, 6位状态)」行转成 `generate_set_pipeline` 需要的行。

    第一行写全量状态，之后每行写与上一行的**状态差** —— 生成脚本时只点差异位，
    这正是「开关 SET」省操作的地方。

    content: [(三位时间字符串, 时点字符串, [6 个 bool]), ...]
    td:      {行号: 延时秒}，缺省 0.015

    返回 [(时刻 "M:SS", 时点, 状态差列表, 延时秒), ...]
    """
    td = td or {}
    steps = []
    for i, (t, time_point, status) in enumerate(content):
        if i == 0:
            diff = list(status)
        else:
            diff = [x != y for x, y in zip(status, content[i - 1][2])]
        steps.append((f"{int(t[:-2])}:{t[-2:]}", time_point, diff, td.get(i, 0.015)))
    return steps


def build_set_nodes(stepname, stepfile):
    """按 SET 步骤构造节点字典（不落盘）。返回 (去掉偏移后的轴名, 节点字典)。"""
    stepname, ubflag = _split_offset(stepname)
    sss = restore_status(stepfile)
    total = len(stepfile)
    finish = f"{stepname}p"

    nodes = _entry_nodes(stepname, first_node=f"{stepname}tc_0")

    # 收尾节点 expected 取最后一行的目标时点
    expected_time = '0:01'
    for i, (t, tp, s, tdelay) in enumerate(stepfile):
        # 焦点提示里的下一个待识别时点
        if i < total - 1:
            t1 = stepfile[i + 1][0]
        else:
            t2 = stepfile[i][0]
            t1 = '0:02' if t2 != '0:01' else '0:01'
        expected_time = t1
        next_step = f"{stepname}tc_{i + 1}" if i < total - 1 else finish

        if tp != '6':
            nodes[f"{stepname}tc_{i}"] = {
                "recognition": "OCR",
                "post_delay": tdelay * 1000,
                "roi": [1075, 20, 48, 27],
                "focus": True,
                "focus_tip": f"已识别{t},等待{int(tp)}号位ub",
                "expected": [t],
                "pre_delay": 15,
                "rate_limit": 30,
                "timeout": 500000,
                "next": [f"{stepname}tpc_{i}"],
                "action": "DoNothing",
            }
            nodes[f"{stepname}btpc_{i}"] = {
                "recognition": "ColorMatch",
                "roi": [ubflag[int(tp) - 1], 695, 40, 5],
                "action": "DoNothing",
                "count": 199,
                "upper": [80, 240, 255],
                "lower": [30, 195, 210],
                "rate_limit": 30,
                "timeout": 500000,
                "next": [f"{stepname}tpc_{i}"],
            }
            nodes[f"{stepname}tpc_{i}"] = {
                "threshold": 0.90,
                "recognition": "TemplateMatch" if int(tp) != 0 else "DirectHit",
                "roi": [ubflag[int(tp) - 1], 687, 25, 20],
                "focus": True,
                "focus_tip": [f"预计点击后状态为{sss[i]}", f"等待识别{t1}"],
                "action": "DoNothing",
                "template": ["aub.png"],
                "pre_delay": 50,
                "post_delay": 50,
                "rate_limit": 100,
                "timeout": 500000,
                "next": [f"{stepname}c1_{i}", f"{stepname}c2_{i}", f"{stepname}c3_{i}",
                         f"{stepname}c4_{i}", f"{stepname}c5_{i}", f"{stepname}c6_{i}",
                         next_step],
            }
            # 1~5 号位 UB 点击位；注意 x 坐标在原实现中并不等距
            positions = [300, 460, 660, 780, 940]
            for k in range(5):
                nodes[f"{stepname}c{k + 1}_{i}"] = {
                    "recognition": "DirectHit",
                    "pre_delay": 15,
                    "post_delay": 15,
                    "enabled": bool(s[k]),
                    "action": "Click",
                    "target": [positions[k], 550, 50, 50],
                    "rate_limit": 30,
                    "timeout": 500000,
                    "next": [f"{stepname}c{n}_{i}" for n in range(k + 2, 7)] + [next_step],
                }
            # 6 号位为 auto 开关
            nodes[f"{stepname}c6_{i}"] = {
                "recognition": "DirectHit",
                "pre_delay": 15,
                "post_delay": 15,
                "enabled": bool(s[5]),
                "action": "Click",
                "target": [1195, 537, 30, 30],
                "rate_limit": 30,
                "timeout": 500000,
                "next": [next_step],
            }
        else:
            nodes[f"{stepname}tc_{i}"] = {
                "recognition": "OCR",
                "post_delay": tdelay * 1000,
                "roi": [1075, 20, 48, 27],
                "focus": True,
                "focus_tip": f"已识别{t},自动点击卡帧按钮",
                "expected": [t],
                "pre_delay": 15,
                "rate_limit": 30,
                "timeout": 500000,
                "next": [f"{stepname}tpc_{i}"],
                "action": "DoNothing",
            }
            nodes[f"{stepname}tpc_{i}"] = {
                "threshold": 0.90,
                "recognition": "TemplateMatch",
                "focus": True,
                "focus_tip": ["自行目压,目押结束解除暂停"],
                "action": "Click",
                "template": ["kz.png"],
                "pre_delay": 50,
                "post_delay": 50,
                "rate_limit": 100,
                "timeout": 5000000,
                "next": [next_step],
            }

    nodes[finish] = _finish_node(expected_time)
    return stepname, nodes


def generate_set_pipeline(stepname, stepfile, meta=None):
    """开关SET模式。

    stepfile: [(时间, 号位, 状态差分, 延时秒), ...]
    meta:     显式传入的原始轴信息（含余刀剩余时间）；不传则从 stepfile 还原。
    """
    stripped, nodes = build_set_nodes(stepname, stepfile)
    if meta is None:
        meta = _meta_from_set_steps(stepfile)
    return _save_and_register(stripped, nodes, meta=meta)


def parse_ub_steps(stepfile):
    """把单次UB的指令串切成步骤列表。

    返回 `[(kind, value)]`，kind 取值：

    ============  ==============================  ==================
    kind          含义                            value
    ============  ==============================  ==================
    ``click``     点击该号位角色的 UB              号位 1~5
    ``auto``      开 auto 等该角色自动 UB 后关     号位 1~5
    ``delay``     延时                            秒数
    ``wait``      等倒计时读到 M:SS                ``"M:SS"``
    ``frame``     卡帧目押                        ``None``
    ============  ==============================  ==================

    反斜杠与斜杠会被忽略；其余字符抛 KeyError（与旧实现一致）。
    抽出来是为了让 `generate_single_ub_pipeline` 与命令行反解共用同一套语法。
    """
    steps = []
    i = 0
    while i < len(stepfile):
        c = stepfile[i]
        if c.isdigit():
            steps.append(("click", int(c)))
            i += 1
        elif c in ('a', 'A') and i + 1 < len(stepfile) and stepfile[i + 1].isdigit():
            steps.append(("auto", int(stepfile[i + 1])))
            i += 2
        elif c in ('d', 'D') and i + 1 < len(stepfile) and stepfile[i + 1].isdigit():
            steps.append(("delay", int(stepfile[i + 1])))
            i += 2
        elif c in ('s', 'S') and i + 3 < len(stepfile) and all(x.isdigit() for x in stepfile[i + 1:i + 4]):
            steps.append(("wait", f"{stepfile[i + 1]}:{stepfile[i + 2:i + 4]}"))
            i += 4
        elif c == 'k':
            steps.append(("frame", None))
            i += 1
        elif c in ('\\', '/'):
            i = i + 1
        else:
            raise KeyError(f"Invalid character '{c}' in stepfile at position {i}")
    return steps


def build_single_ub_nodes(stepname, stepfile, namelist, speed=200):
    """按单次UB指令构造节点字典（不落盘）。返回 (去掉偏移后的轴名, 节点字典)。"""
    stepname, ubflag = _split_offset(stepname)

    nodes = _entry_nodes(stepname, first_node=f"{stepname}0",
                         start_tip="注意关闭属性动画和多目标动画")

    j = -1
    for j, (kind, value) in enumerate(parse_ub_steps(stepfile)):
        if kind == "click":
            n = value
            name = namelist[n - 1]
            nodes[f"{stepname}{j}"] = {
                "recognition": "DirectHit",
                "pre_delay": 300,
                "post_delay": 500,
                "action": "Click",
                "focus": True,
                "focus_tip": f"点击{name}",
                "target": [140 + n * 160, 550, 50, 50],
                "rate_limit": 1000,
                "timeout": 500000,
                "next": [f"{stepname}{j}done"],
            }
            nodes[f"{stepname}{j}done"] = {
                "threshold": 0.5,
                "recognition": "TemplateMatch",
                "roi": [200 + 160 * n, 505, 50, 50],
                "inverse": True,
                "action": "DoNothing",
                "template": ["mfd.png"],
                "pre_delay": speed,
                "post_delay": speed,
                "rate_limit": 2 * speed,
                "timeout": 500000,
                "next": [f"{stepname}{j}_done"],
            }
            nodes[f"{stepname}{j}_done"] = {
                "threshold": 0.5,
                "recognition": "TemplateMatch",
                "roi": [200 + 160 * n, 505, 50, 50],
                "focus": True,
                "focus_tip": f"{name}已ub",
                "inverse": True,
                "action": "DoNothing",
                "template": ["mfd.png"],
                "pre_delay": speed,
                "post_delay": speed,
                "rate_limit": 2 * speed,
                "timeout": 500000,
                "next": [f"{stepname}{j + 1}"],
            }
        elif kind == "auto":
            n = value
            name = namelist[n - 1]
            nodes[f"{stepname}{j}"] = {
                "recognition": "DirectHit",
                "pre_delay": speed,
                "post_delay": speed,
                "action": "Click",
                "focus": True,
                "focus_tip": f"开auto,等待{name}自动ub",
                "target": [1195, 537, 30, 30],
                "rate_limit": speed * 3,
                "timeout": 500000,
                "next": [f"{stepname}{j}check"],
            }
            nodes[f"{stepname}{j}check"] = {
                "threshold": 0.90,
                "recognition": "TemplateMatch",
                "roi": [ubflag[n - 1], 687, 25, 20],
                "focus": True,
                "focus_tip": f"{name}已自动ub",
                "action": "DoNothing",
                "template": ["aub.png"],
                "pre_delay": speed,
                "post_delay": speed,
                "rate_limit": speed * 3,
                "timeout": 500000,
                "next": [f"{stepname}{j}done"],
            }
            nodes[f"{stepname}{j}done"] = {
                "recognition": "DirectHit",
                "pre_delay": speed,
                "post_delay": speed * 2,
                "action": "Click",
                "focus": True,
                "focus_tip": "关auto",
                "target": [1195, 537, 30, 30],
                "rate_limit": speed * 3,
                "timeout": 500000,
                "next": [f"{stepname}{j + 1}"],
            }
        elif kind == "delay":
            t = value
            nodes[f"{stepname}{j}"] = {
                "recognition": "DirectHit",
                "pre_delay": 15,
                "post_delay": t * 1000,
                "rate_limit": 1000,
                "timeout": 500000,
                "action": "DoNothing",
                "next": [f"{stepname}{j + 1}"],
            }
        elif kind == "wait":
            tp = value
            nodes[f"{stepname}{j}"] = {
                "recognition": "OCR",
                "post_delay": 15,
                "roi": [1075, 20, 48, 27],
                "focus": True,
                "focus_tip": f"已识别{tp}",
                "expected": [tp],
                "pre_delay": 15,
                "rate_limit": 30,
                "timeout": 500000,
                "action": "DoNothing",
                "next": [f"{stepname}{j + 1}"],
            }
        else:  # frame：卡帧目押
            nodes[f"{stepname}{j}"] = {
                "recognition": "OCR",
                "threshold": 0.75,
                "action": "Click",
                "expected": ["卡帧|菜单"],
                "pre_delay": speed,
                "post_delay": speed,
                "rate_limit": 100,
                "timeout": 5000000,
                "next": [f"{stepname}{j}_e"],
            }
            nodes[f"{stepname}{j}_e"] = {
                "recognition": "OCR",
                "threshold": 0.75,
                "focus": True,
                "focus_tip": ["自行目压,目押完毕点击 设定"],
                "action": "Click",
                "expected": ["卡帧|菜单"],
                "pre_delay": speed,
                "post_delay": speed,
                "rate_limit": 100,
                "timeout": 5000000,
                "next": [f"{stepname}{j}gb"],
            }
            nodes[f"{stepname}{j}gb"] = {
                "recognition": "TemplateMatch",
                "pre_delay": speed,
                "post_delay": speed,
                "template": ["gb.png"],
                "action": "Click",
                "next": [f"{stepname}{j}done"],
            }
            nodes[f"{stepname}{j}done"] = {
                "recognition": "TemplateMatch",
                "pre_delay": speed,
                "post_delay": speed * 3,
                "template": ["fh.png"],
                "action": "Click",
                "next": [f"{stepname}{j + 1}"],
            }
    nodes[f"{stepname}{j + 1}"] = _finish_node("0:01")
    return stepname, nodes


def generate_single_ub_pipeline(stepname, stepfile, namelist, speed=200, meta=None):
    """单次UB模式。

    stepfile: 指令串，支持 数字(点击UB) / a+数字(开auto) / d+数字(延时)
              / s+三位数(等倒计时) / k(卡帧)，反斜杠与斜杠会被忽略
    namelist: 五个角色名，与位置顺序一一对应
    meta:     显式传入的原始轴信息（含余刀剩余时间）；不传则按默认 130 记录。
    """
    stripped, nodes = build_single_ub_nodes(stepname, stepfile, namelist, speed)
    if meta is None:
        meta = make_ub_meta(stepfile, namelist, DEFAULT_REMAINING, speed=speed)
    return _save_and_register(stripped, nodes, meta=meta)


# ================================================================ 派发时余刀支持
def _stepname_for_entry(entry, fallback=""):
    text = str(entry or "").strip()
    if text.endswith("entry") and len(text) > 5:
        return text[:-5]
    return str(fallback or text)


def _read_interface(base_dir):
    path = Path(base_dir) / "interface.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                  # noqa: BLE001
        return None


def _task_meta(base_dir, task_name=None, entry=None):
    data = _read_interface(base_dir)
    if not isinstance(data, dict):
        return None
    tasks = data.get("task") or []
    by_entry = None
    for task in tasks:
        if not isinstance(task, dict):
            continue
        meta = task.get(_META_KEY)
        if task_name and task.get("name") == task_name and isinstance(meta, dict):
            return meta
        if entry and task.get("entry") == entry and isinstance(meta, dict):
            by_entry = meta
    return by_entry


def _pipeline_data(base_dir, stepname):
    path = Path(base_dir) / "resource" / "pipeline" / f"{stepname}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"脚本内容不是对象：{path}")
    return data


def _detect_kind(stepname, data):
    keys = list(data.keys())
    if f"{stepname}tc_0" in data or any(k.startswith(stepname + "tc_") for k in keys):
        return "set"
    if f"{stepname}p" in data:
        return "set"
    if f"{stepname}0" in data or f"{stepname}0done" in data:
        return "ub"
    if any(k.startswith(stepname) and k[len(stepname):].isdigit() for k in keys):
        return "ub"
    return ""


def _node_focus_text(node):
    value = node.get("focus_tip")
    if value is None:
        focus = node.get("focus")
        if isinstance(focus, dict):
            value = focus.get("Node.Recognition.Succeeded")
            if value is None:
                for item in focus.values():
                    value = item
                    break
        elif isinstance(focus, str):
            value = focus
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " / ".join(str(x) for x in value if isinstance(x, str))
    return ""


def _replace_in_value(value, old, new):
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replace_in_value(item, old, new) for item in value]
    if isinstance(value, tuple):
        return tuple(_replace_in_value(item, old, new) for item in value)
    if isinstance(value, dict):
        return {key: _replace_in_value(item, old, new) for key, item in value.items()}
    return value


def _replace_focus_time(node, old, new):
    if "focus_tip" in node:
        node["focus_tip"] = _replace_in_value(node["focus_tip"], old, new)
    if "focus" in node:
        node["focus"] = _replace_in_value(node["focus"], old, new)


def _meta_from_set_nodes(stepname, data):
    """从旧版（无 axis_meta）SET 脚本还原原始行。

    时间取 tc_i 的 expected；时点取提示文字「等待 N 号位ub / 卡帧」；
    每行状态由各 c1~c6 节点的 enabled 开关逐行累计异或还原成绝对值。
    """
    prefix = stepname + "tc_"
    indices = sorted(
        int(key[len(prefix):]) for key in data
        if key.startswith(prefix) and key[len(prefix):].isdigit())
    if not indices:
        raise ValueError("脚本里找不到 SET 时间节点，无法还原轴")
    prev = [False] * 6
    rows = []
    for index in indices:
        node = data.get(f"{stepname}tc_{index}") or {}
        expected = node.get("expected") or []
        if not expected:
            continue
        time_code = _time_to_code(expected[0])
        text = _node_focus_text(node)
        if "卡帧" in text:
            tp = "6"
        else:
            match = re.search(r"等待\s*(\d+)\s*号位", text)
            tp = match.group(1) if match else "0"
        flags = []
        for slot in range(1, 7):
            click = data.get(f"{stepname}c{slot}_{index}") or {}
            flags.append(bool(click.get("enabled", True)))
        state = [bool(prev[k]) ^ flags[k] for k in range(6)]
        prev = state
        delay = float(node.get("post_delay", 15.0) or 15.0) / 1000.0
        rows.append({
            "time": time_code,
            "tp": tp,
            "state": state,
            "delay": delay,
        })
    if not rows:
        raise ValueError("SET 脚本里没有可用的时间行")
    # 第一行由「初始状态」固定写成 124（即 1:24 起手）。若脚本生成时已经被
    # 按某个剩余时间平移过，则第一行会比 1:24 小，可由它反推生成时的基准。
    first_seconds = _code_to_seconds(rows[0]["time"])
    base_remaining = DEFAULT_REMAINING
    inferred_seconds = first_seconds + 6      # 124 -> 84 秒，对应基准 90 秒
    if 21 <= inferred_seconds <= 99:
        candidate = remaining_from_seconds(inferred_seconds)
        if 21 <= candidate <= 130:
            base_remaining = candidate
    return {
        "kind": "set",
        "base_remaining": base_remaining,
        "generated_remaining": base_remaining,
        "rows": rows,
    }


def _patch_ub_nodes(stepname, data, remaining, base_remaining=DEFAULT_REMAINING):
    """旧版（无 axis_meta）单次UB：直接平移等待节点并跳过平移后 <1 秒的等待。"""
    delta = (remaining_to_seconds(base_remaining)
             - remaining_to_seconds(normalize_remaining(remaining)))
    if delta == 0:
        return data
    main_re = re.compile(r"^" + re.escape(stepname) + r"\d+$")
    keys = [key for key in data if main_re.match(key)]
    keys.sort(key=lambda key: int(key[len(stepname):]))
    for key in keys:
        node = data.get(key)
        if not isinstance(node, dict):
            continue
        if node.get("recognition") != "OCR" or node.get("action") != "DoNothing":
            continue
        expected = node.get("expected") or []
        if len(expected) != 1 or not isinstance(expected[0], str):
            continue
        old = expected[0].strip()
        if not re.fullmatch(r"\d+:\d{2}", old):
            continue
        adjusted = _colon_to_seconds(old) - delta
        if adjusted < 1:
            nexts = node.get("next") or []
            target = nexts[0] if nexts else None
            if target:
                for other_name, other in data.items():
                    if other_name == key or not isinstance(other, dict):
                        continue
                    other_next = other.get("next")
                    if not isinstance(other_next, list) or key not in other_next:
                        continue
                    index = other_next.index(key)
                    if target in other_next:
                        other_next.pop(index)
                    else:
                        other_next[index] = target
            node["next"] = []
            continue
        new_time = _seconds_to_colon(adjusted)
        node["expected"] = [new_time]
        _replace_focus_time(node, old, new_time)
    return data


def _set_steps_for_target(meta, target):
    """按目标余刀把 SET 轴的 meta 行平移成 build_set_steps 的 steps。"""
    rows = []
    td = {}
    for index, item in enumerate(meta.get("rows") or []):
        rows.append((
            item.get("time", "000"),
            str(item.get("tp", "0")),
            list(item.get("state") or [False] * 6),
        ))
        td[index] = float(item.get("delay", 0.015))
    shifted_rows, shifted_td = shift_set_content(
        rows, td, target, meta.get("base_remaining", DEFAULT_REMAINING))
    return build_set_steps(shifted_rows, shifted_td)


def _build_override_from_meta(stepname, meta, target):
    kind = str(meta.get("kind") or "")
    base = meta.get("base_remaining", DEFAULT_REMAINING)
    if kind == "set":
        steps = _set_steps_for_target(meta, target)
        _stripped, nodes = build_set_nodes(stepname, steps)
        _normalize_focus(nodes)
        return nodes
    if kind == "ub":
        stepfile = meta.get("stepfile")
        namelist = meta.get("namelist") or []
        if stepfile is not None and namelist:
            shifted = shift_ub_inst(stepfile, target, base)
            _stripped, nodes = build_single_ub_nodes(
                stepname, shifted, list(namelist), int(meta.get("speed", 200)))
            _normalize_focus(nodes)
            return nodes
    raise ValueError("这条轴缺少可用的原始时间信息，无法应用余刀剩余时间")


def remaining_default(base_dir, task_name=None, entry=None):
    """这条原生轴默认的余刀剩余时间（取生成时的值；旧脚本从节点反推）。"""
    meta = _task_meta(base_dir, task_name, entry)
    if isinstance(meta, dict):
        try:
            return normalize_remaining(
                meta.get("generated_remaining", meta.get("base_remaining", DEFAULT_REMAINING)))
        except (TypeError, ValueError):
            pass
    stepname = _stepname_for_entry(entry, task_name)
    try:
        data = _pipeline_data(base_dir, stepname)
        kind = _detect_kind(stepname, data)
        if kind == "set":
            meta = _meta_from_set_nodes(stepname, data)
            return normalize_remaining(meta["base_remaining"])
    except Exception:                                  # noqa: BLE001
        pass
    return DEFAULT_REMAINING


def runtime_override(base_dir, task_name, entry, remaining):
    """按派发时填的余刀剩余时间构造整份节点覆盖（供 Resource.override_pipeline）。"""
    target = normalize_remaining(remaining)
    stepname = _stepname_for_entry(entry, task_name)
    meta = _task_meta(base_dir, task_name, entry)
    if isinstance(meta, dict) and meta.get("kind") in ("set", "ub"):
        try:
            return _build_override_from_meta(stepname, meta, target)
        except ValueError:
            # meta 不完整时退回从已生成节点还原
            pass

    data = _pipeline_data(base_dir, stepname)
    kind = _detect_kind(stepname, data)
    if kind == "set":
        meta = _meta_from_set_nodes(stepname, data)
        return _build_override_from_meta(stepname, meta, target)
    if kind == "ub":
        patched = copy.deepcopy(data)
        _patch_ub_nodes(stepname, patched, target, DEFAULT_REMAINING)
        _normalize_focus(patched)
        return patched
    raise ValueError("这条轴不是原生 SET / 单UB 脚本，无法应用余刀剩余时间")


def verification_plan(base_dir, task_name, entry, remaining=None, nodes=None):
    """构造打轴核对的计划（供 dispatch 时传给执行器）。

    - 开关 SET：kind="set"，rows[i] 含按余刀平移后第 i 行的累积预期状态
      （[SET1..SET5, auto]）和该行会触发的点击节点名 click_nodes。
    - 单 UB：kind="ub"，核对规则是画面出现双 SET 即异常；click_nodes 为
      本次实际节点覆盖里所有 Click 节点名（用于判断点击事件）。
    - 其它/拿不到信息：返回 None（不启用核对）。
    """
    stepname = _stepname_for_entry(entry, task_name)
    meta = _task_meta(base_dir, task_name, entry)
    kind = ""
    if isinstance(meta, dict) and meta.get("kind") in ("set", "ub"):
        kind = meta["kind"]
    if not kind:
        try:
            data = _pipeline_data(base_dir, stepname)
            kind = _detect_kind(stepname, data)
            if kind == "set" and not isinstance(meta, dict):
                meta = _meta_from_set_nodes(stepname, data)
        except Exception:                              # noqa: BLE001
            return None
    if kind == "ub":
        source = nodes
        if not isinstance(source, dict):
            try:
                source = _pipeline_data(base_dir, stepname)
            except Exception:                          # noqa: BLE001
                source = {}
        click_nodes = [
            node_name for node_name, node in (source or {}).items()
            if isinstance(node, dict)
            and str(node.get("action", "")).lower() == "click"
        ]
        return {
            "kind": "ub",
            "mode": "double_set",
            "step": stepname,
            "click_nodes": click_nodes,
        }
    if kind != "set" or not isinstance(meta, dict):
        return None
    if remaining is not None:
        try:
            target = normalize_remaining(remaining)
        except (TypeError, ValueError):
            return None
    else:
        try:
            target = normalize_remaining(
                meta.get("generated_remaining",
                         meta.get("base_remaining", DEFAULT_REMAINING)))
        except (TypeError, ValueError):
            target = DEFAULT_REMAINING
    try:
        steps = _set_steps_for_target(meta, target)
    except Exception:                                  # noqa: BLE001
        return None
    current = [False] * 6
    rows = []
    for index, (time_text, tp, diff, _delay) in enumerate(steps):
        click_nodes = []
        if str(tp) != "6":
            changed = [slot for slot in range(6) if diff[slot]]
            for slot in range(6):
                if diff[slot]:
                    current[slot] = not current[slot]
            click_nodes = [f"{stepname}c{slot + 1}_{index}" for slot in changed]
        rows.append({
            "index": index,
            "time": time_text,
            "tp": str(tp),
            "state": list(current),
            "click_nodes": click_nodes,
        })
    return {"kind": "set", "step": stepname, "rows": rows}
