"""Small factual boundary shared with the story Chatflow Code node."""
import re


def recall_question(query):
    return bool(re.search(r"(?:记得|回忆|上次|以前|之前|曾经).*(?:什么|哪|谁|吗|么|[?？])|"
                          r"(?:带|物件|物品|名字).{0,12}(?:什么|哪|谁)|"
                          r"(?:什么|哪|谁).{0,12}(?:带|物件|物品|名字)", query))


def player_statement(query):
    if recall_question(query):
        return False
    if re.search(r"我(?:随身)?(?:带着|携带|带了)|我叫|我的名字是|我把|现在我|我现在", query):
        return True
    return not bool(re.search(r"什么|哪里|是谁|吗|么|[?？]", query))


def grounded_recall(query, facts):
    """Quote recorded player input rather than ask a small model to resolve facts."""
    if not recall_question(query):
        return None
    texts = [x["text"] for x in facts]
    if not texts:
        return "档案馆还没有你已确认的往期设定。告诉我一件随身物品或一位同行者，就能开启冒险；之后换个新对话也能找回这段记录。"
    if re.search(r"带|物件|物品", query):
        matching = [x for x in texts if re.search(r"带着|携带|带了|改带|随身带", x)]
        if matching:
            return "关于随身物品，你最近一次留下的原话是：\n“" + matching[-1] + "”"
    if re.search(r"名字|我叫|我是谁", query):
        matching = [x for x in texts if re.search(r"我叫|我的名字是", x)]
        if matching:
            return "关于名字，你最近一次留下的原话是：\n“" + matching[-1] + "”"
    return "长期档案保存了这些玩家原话（按先后顺序，后续变更以较新的原话为准）：\n" + "\n".join("“" + x + "”" for x in texts)
