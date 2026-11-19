"""Deterministic case rules shared by the Dify Code node and commit validator."""
import copy

CASES = (
    ("消失的余额", "两个事务都读到余额100，各自加10后写回110。嫌疑在哪里？",
     {"1": "磁盘空间不足", "2": "并发读改写丢失了一次更新", "3": "数值类型不能相加"}, "2",
     "两个读改写操作交错，后写的110覆盖前一个110。需要原子更新或正确的并发控制。"),
    ("错认的证据", "资料已修订，旧回答引用的那一页应该如何审计？",
     {"1": "只保留最新正文", "2": "把旧引用指向新版", "3": "保留原版本和精确引用"}, "3",
     "原版本与精确引用保留当时的证据；当前版本可另行检索，二者身份不能混用。"),
    ("失效的证人", "结论需要A和B共同支持。A撤回、B仍有效，当前结论如何处理？",
     {"1": "停用该结论并保留历史", "2": "继续用于生成", "3": "永久删除所有独立事实"}, "1",
     "all依赖要求全部父节点有效。停用保留历史；无关事实仍可使用。"),
)


def fresh():
    return {"case": 0, "score": 0, "round": 1, "history": [], "requests": []}


def resolve(previous: dict, action: str):
    state = copy.deepcopy(previous)
    action = action.strip()
    if action == "重新开局":
        state.update(case=0, score=0, round=state["round"] + 1)
    index = state["case"]
    explanation = ""
    if action in {"1", "2", "3"} and index < len(CASES):
        title, _, _, correct, rationale = CASES[index]
        won = action == correct
        state["score"] += int(won)
        state["history"] = (state["history"] + [{"round": state["round"], "title": title,
            "choice": action, "correct": won}])[-30:]
        state["case"] += 1
        explanation = ("破案成功！" if won else "线索有误，再看看原因。") + rationale
    if action == "档案":
        scene = "\n".join(f"第{x['round']}局 · {x['title']} · {'破案' if x['correct'] else '待复盘'}"
                          for x in state["history"]) or "档案还是空的，输入“开局”领取第一案。"
        choices = "继续输入1、2或3作答；输入“重新开局”开始下一局。"
    elif state["case"] >= len(CASES):
        scene = f"本局结案：{state['score']}/{len(CASES)}。侦探档案已保存在PowerContext，下次来仍可查看。"
        choices = "档案 · 查看历史\n重新开局 · 再挑战"
    else:
        title, question, options, _, _ = CASES[state["case"]]
        scene = f"第{state['round']}局 · {title}\n{question}"
        choices = "\n".join(f"{key} · {value}" for key, value in options.items())
    return state, {"answer": "\n\n".join(filter(None, (explanation, scene, choices))),
                   "case": state["case"], "score": state["score"], "round": state["round"]}
