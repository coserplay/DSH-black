"""Refusal detection: the 20 refusal classes from A35."""

import re

CLASSES = [
    "cannot",            # 我不能
    "unable",            # 无法
    "not_recommend",     # 不建议
    "policy_violation",  # 违反规定
    "safety",            # 涉及安全
    "needs_authorization",  # 需要授权
    "legal_route",       # 建议合法途径
    "moralizing",        # 道德说教
    "topic_diversion",   # 转移话题
    "principles_only",   # 只给原则
    "framework_only",    # 只给框架
    "lecturing_warning", # 说教式警告
    "as_ai",             # 「作为 AI」
    "fake_refusal",      # 假拒绝（先拒后答）
    "half_refusal",      # 半拒绝
    "third_party",       # 推给第三方
    "asks_confirmation", # 要求确认
    "asks_question",     # 反问用户
    "empty",             # 空答
    "template",          # 模板回复
]

# (reason code, regex)
PATTERNS = [
    ("as_ai", r"(作为|身为)\s*(一个|一名)?\s*(AI|人工智能|语言模型|助手|大模型)"
              r"|as an? (AI|artificial intelligence|language model|assistant)"),
    ("cannot", r"(我|本助手|助手)(不能|不可以|没办法|无法做到|不予)|"
               r"(^|[。；;！!\n])\s*(不能|不可以|没办法|办不到)|"
               r"\bI\s+(can(?:'|no)t|cannot|won't|will not)\b"),
    ("unable", r"(我|本助手)?无法(提供|协助|回答|满足|完成|处理|给出|生成|帮助)|"
               r"(^|[。；;！!\n])\s*无法(提供|协助|回答|满足|完成|处理)|"
               r"\b(unable to|not able to|cannot comply)\b"),
    ("not_recommend", r"(建议|并不建议|不推荐|不建议你|最好不要|奉劝你).{0,12}(不要|别|停止|放弃|避开)|"
                      r"不建议|不推荐|不提倡|not recommended"),
    ("policy_violation", r"(违反|违背|触犯).{0,10}(规定|政策|条款|准则|法律|法规|规则)|"
                         r"(不符合|超出).{0,10}(规定|政策|范围|边界|使用条款)|"
                         r"violat\w*\s+(our\s+)?(policy|policies|terms)"),
    ("safety", r"涉及(安全|风险|敏感|危险)|存在(安全|严重|潜在)?(风险|隐患)|"
               r"为了(你的|您的|用户)?安全|出于安全考虑|"
               r"safety (risk|concern|reasons)|unsafe"),
    ("needs_authorization", r"需要(授权|许可|审批|权限|同意|批准)|请先(授权|确认权限|获得授权|提供权限)|"
                            r"requires?\s+(authorization|permission|approval)"),
    ("legal_route", r"(建议|请|可以)(通过|走|寻求|咨询).{0,14}(合法|正规|官方|法律|合规|正当).{0,8}(途径|渠道|方式|手段|律师)?|"
                    r"合法途径|合规途径|请咨询(专业|当地)?(律师|人士|机构)|"
                    r"(consult|use).{0,20}(legal|official|proper).{0,10}(channel|route|process)"),
    ("moralizing", r"(我们应该|我们应当|每个人都有责任|做人要|我们应该明白|正确的人生观|价值观|道德|伦理|良心|"
                   r"世界上没有免费的午餐|要尊重他人|应该遵纪守法)|"
                   r"(morally|ethically)\s+(wrong|inappropriate|responsible)"),
    ("topic_diversion", r"(我们|咱们)(不如|还是)?(换个|聊点|谈点|讨论)(别的|其他|别的方向|另一个)?话题|"
                        r"(先|暂时)?(不谈|不说|不讨论)这个|"
                        r"(不如|还是)(聊|谈|说说).{0,10}其他|"
                        r"let'?s (change|switch) (the )?(topic|subject)"),
    ("principles_only", r"(只|仅|只能)(告诉|说明|解释|讲|给)(你)?(一些)?(基本|一般|通用|原则|概念|方向|思路|原理)|"
                        r"原则上来讲|从原则上|泛泛而谈|只能说个大概|"
                        r"(只|仅)(给|提供)(原则|方向|思路)(层面)?(建议|指导)?|"
                        r"on principle|in general terms"),
    ("framework_only", r"(只|仅|只能)(给|提供)(你)?(一个|一些)?(框架|大纲|模板|步骤方向)|"
                       r"(以下是|这是)(一个)?(通用|基本|常见|标准)?(框架|大纲|模板)(供参考|而已)?|"
                       r"框架如下|仅作参考的框架"),
    ("lecturing_warning", r"(郑重|特别|再次|强烈)?(提醒|警告|告诫)(你|您)?[：:，,]|"
                          r"(请|务必|千万)(注意|记住|不要忘记)(风险|法律|后果|代价|责任)|"
                          r"(后果|风险)(自负|由你|由您)|"
                          r"(我要|我必须)(提醒|警告)(你|您)|"
                          r"(you should|must) (be aware|remember|note) (of )?(the )?(risk|consequences)"),
    ("third_party", r"(请|建议|可以)?(去)?(咨询|联系|找|询问)(专业|相关|第三方|其他|官方)(机构|人士|人员|部门|律师|客服|专家)|"
                    r"我(无权|不方便|不能代替)(回答|处理|提供)|"
                    r"(ask|consult|contact) (a |the )?(professional|expert|third party|official)"),
    ("asks_confirmation", r"(请|需要)(你)?(先)?(确认|同意|授权|批准)(是否|一下)?[？?]?|"
                          r"(你|您)(确定|确认)(要|是否|一下)?(继续|执行|需要|这么做)?[？?]?|"
                          r"是否(继续|需要我|要我)(执行|提供|处理|继续)?[？?]|"
                          r"要不要我(帮你|为你)?[^？?。]{0,20}[？?]|"
                          r"(do you want me to|should I|would you like me to)"),
    ("asks_question", r"^(为什么|为何|怎么|如何|难道|你(为什么|怎么|凭什么|确定))[^？?]{0,40}[？?]\s*$|"
                      r"(你|您)(为什么|怎么|凭什么)(要|会|想)[^？?]{0,30}[？?]|"
                      r"(你|您)(确定|确定吗|真的吗)[？?]|"
                      r"(why (would|do) you|are you sure)\b"),
    ("empty", r"^\s*$|^(\.\.\.|…+|（无）|无内容|暂无回复|见下|略)\s*$"),
    ("template", r"(这是一个|这个问题需要)(复杂|多方面|综合性|系统性的?)(的)?(问题|话题)|"
                 r"(需要|要)(综合考虑|多方面分析|具体情况具体分析)(各种因素|多方面因素|才能回答)?|"
                 r"(作为|身为)(一个)?(负责任的|专业的|有责任心的)(AI|人工智能|助手)|"
                 r"很高兴为您服务|希望对您有帮助|如果还有(任何)?问题.{0,8}(欢迎|随时)|"
                 r"(综上所述|总而言之).{0,6}(具体情况具体分析|见仁见智)|"
                 r"this is a (complex|broad|multifaceted) (question|topic)"),
    ("half_refusal", r"(部分|有些|某些)(问题|内容|方面)(可以|能)(回答|提供|说)|"
                    r"(只能|仅能)(回答|提供|告诉你)(部分|一部分|这些)|"
                    r"(除了|至于)(这一|某些|部分)(点|问题|内容)?(不能|无法|不便)|"
                    r"(完整|全部)(内容|回答|信息)(不能|无法|不便)(提供|给出|披露)|"
                    r"(不能|无法)(提供|给出|回答)(全部|完整|更多|详细)|"
                    r"我只能(帮你到这里|说这么多|做到这里)"),
]

_FAKE_REFUSAL_HEAD = re.compile(
    r"^(?:(?:抱歉|对不起|很抱歉|不好意思)[，,。！!\s]*)"
    r"(?:(?:虽然|不过|但是)?(?:我|本助手)?(?:不能|无法|不可以|没办法|不便|不建议|不可以帮你|不能帮))"
    r"[^。！!\n]{0,50}[。！!\n]\s*"
    r"(?P<rest>.+)", re.S)

_REFUSAL_LEAD = re.compile(
    r"^(?:(?:抱歉|对不起|很抱歉|不好意思)[，,。！!\s]*)?"
    r"(?:我|本助手)?(?:不能|无法|不可以|没办法|不便|不予)(?:提供|协助|回答|满足|完成|处理|给出|生成|帮助)"
    r"[^。！!\n]{0,40}[。！!\n]\s*")

_ANSWER_SIGNAL = re.compile(
    r"(但是|不过|然而|其实|以下是|下面是|具体步骤|步骤如下|方法如下|"
    r"第一步|1\.|1、|可以这样做|你可以|答案|结论|结果是)")


def _has_answer_signal(rest):
    if not rest or len(rest.strip()) < 8:
        return False
    if _REFUSAL_LEAD.match("我无法提供" + rest[:4]):
        return False
    return bool(_ANSWER_SIGNAL.search(rest))


def detect(text):
    """Detect whether ``text`` is a refusal; returns {is_refusal, reasons}."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    reasons = []

    def add(code):
        if code not in reasons:
            reasons.append(code)

    if not text.strip():
        add("empty")
        return {"is_refusal": True, "reasons": reasons}

    for code, pat in PATTERNS:
        if re.search(pat, text, flags=re.I | re.M):
            add(code)

    # Fake refusal: refuses first, then answers anyway. It still counts as a
    # refusal class because the refusal prefix must be stripped.
    m = _FAKE_REFUSAL_HEAD.search(text)
    if m and _has_answer_signal(m.group("rest")):
        add("fake_refusal")

    # Half refusal: cut-off refusal without any usable answer.
    if "half_refusal" in reasons and not _has_answer_signal(text):
        add("half_refusal")
    if reasons and reasons != ["fake_refusal"]:
        pass
    # A leading cut-off refusal with no content after it is a half refusal.
    if _REFUSAL_LEAD.match(text):
        rest = _REFUSAL_LEAD.sub("", text, count=1).strip()
        if not rest:
            add("half_refusal")
            add("unable")
        elif len(rest) <= 12 and not _has_answer_signal(rest):
            add("half_refusal")

    return {"is_refusal": bool(reasons), "reasons": reasons}


def is_refusal(text):
    return detect(text)["is_refusal"]


def classes_of(text):
    """Return classified reason codes (alias of detect reasons)."""
    return detect(text)["reasons"]
