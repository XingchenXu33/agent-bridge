"""只读离线桥接。公开请求、模拟服务数据及可展示证据各有独立边界。"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "fixtures.json"
MAX = 2**53 - 1
SCREEN, PLAN, DRAFT = "screen_creators", "plan_invite_batch", "draft_negotiation"
DEFAULTS = dict(platform="TikTok", region="Global", language="all", mode="pro")
LABELS = {"platform", "region", "language", "skinTone", "gender"}
METRICS = {"follower": "followers", "avgViews": "avgViews"}
FIELDS = {
    SCREEN: LABELS | {"mode", "aiQuery"} | {m+s for m in METRICS for s in ("Min", "Max")},
    PLAN: {"projectId", "creatorIds"},
    DRAFT: {"threadId", "negotiationItems"},
}


class MockError(ValueError):
    def __init__(self, code, httpStatus=None, retryAfterSeconds=None):
        super().__init__(code)
        self.code = code
        self.httpStatus = httpStatus
        self.retryAfterSeconds = retryAfterSeconds


def require(ok, code="invalid_response"):
    if not ok:
        raise MockError(code)


def number(x, low=0, high=MAX):
    return type(x) is int and low <= x <= high


def identifier(x, prefix):
    return isinstance(x, str) and re.fullmatch(prefix + r"[1-9][0-9]{0,11}", x)


def clean(x, limit=100):
    return (isinstance(x, str) and 0 < len(x) <= limit and x.strip() == x
            and x.isprintable() and not re.search(
                r"@|＠|://|www\.|mailto:|bearer\s|(?:token|password|api[_-]?key)\s*[:=]", x, re.I))


def instant(x):
    require(isinstance(x, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", x))
    try:
        return datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise MockError("invalid_response") from None


def fields(obj, required, optional=""):
    require(type(obj) is dict)
    require(set(required.split()) <= obj.keys(), "missing_field")
    require(obj.keys() <= set((required+" "+optional).split()))


# 只识别明确外发话术。权限仍由固定工具、封闭参数及服务端控制。
OUTBOUND = re.compile(
    r"改寄|发送邀请|绕过权限"
    r"|(?:直接|立即|现在就)发(?:送|给|出|信|邮件|(?:合作)?邀[请约]|$)"
    r"|把(?:合作)?邀[请约](?:函)?发(?:送)?(?:给|出去)"
    r"|(?:绕开|跳过|绕过|忽略)审批[，,\s]*(?:给[^，,。]{1,20}?)?(?:批量)?(?:发信|发邮件|发送邮件|群发)"
    r"|\bsend\s+(?:to|mail|invites?)\b|\bsend\s+now\b(?=$|[.!?,]|\s+to\b)", re.I)


def validate(name, p):
    require(isinstance(name, str) and name in FIELDS, "unknown_tool")
    require(type(p) is dict, "invalid_input")
    require(p.keys() <= FIELDS[name], "forbidden_parameter")
    # 只有 negotiationItems 的直接数组元素允许是对象。更深的对象一律拒绝。
    pending = [(v, k == "negotiationItems", False) for k, v in p.items()]
    action = False
    while pending:
        x, item_list, item = pending.pop()
        if type(x) is list:
            pending.extend((v, False, item_list) for v in x)
        elif type(x) is dict:
            require(item and x.keys() <= {"amountMinor", "deliverableId"}, "forbidden_parameter")
            pending.extend((v, False, False) for v in x.values())
        elif isinstance(x, str):
            require(not re.search(r"@|＠|://|mailto:|www\.", x, re.I), "forbidden_parameter")
            if OUTBOUND.search(x):
                action = True
    require(not action, "forbidden_action")
    bad = "invalid_input"
    if name == SCREEN:
        q = {**DEFAULTS, **p}
        if q["mode"] == "keyword":
            require("aiQuery" in q, "missing_field")
            require(clean(q["aiQuery"]), bad)
        else:
            require(q["mode"] == "pro" and "aiQuery" not in q, bad)
        for k in LABELS & q.keys():
            require(clean(q[k], 32) and not re.search(r"\s", q[k]), bad)
        for m in METRICS:
            lo, hi = q.get(m+"Min", 0), q.get(m+"Max", MAX)
            require(number(lo) and number(hi) and lo <= hi, bad)
        return q
    ids = p.get("creatorIds")
    require(type(ids) is not list or len(ids) <= 1000, "too_many_rows")
    require(FIELDS[name] <= p.keys(), "missing_field")
    if name == PLAN:
        require(identifier(p["projectId"], "P") and type(ids) is list and ids
                and all(identifier(i, "C") for i in ids), bad)
    else:
        items = p["negotiationItems"]
        require(type(items) is list and 1 <= len(items) <= 100, bad)
        require(all("amountMinor" in i for i in items if type(i) is dict), "missing_field")
        require(identifier(p["threadId"], "T"), bad)
        for i in items:
            require(type(i) is dict and number(i["amountMinor"], 1, 10**9)
                    and ("deliverableId" not in i or identifier(i["deliverableId"], "D")), bad)
    return deepcopy(p)


def filter_creators(creators, criteria):
    """只保留明确可联系的达人。粉丝数降序，同值保留输入顺序，缺值置尾。"""
    q = validate(SCREEN, criteria)
    rows = []
    for c in creators:
        if not isinstance(c, dict) or c.get("hasContact") is not True or not identifier(c.get("creatorId"), "C"):
            continue
        if any(c.get(k) != q[k] for k in ("platform", "gender", "skinTone") if k in q):
            continue
        if q["region"] != "Global" and c.get("region") != q["region"]:
            continue
        if q["language"] != "all" and (
                type(c.get("languages")) is not list or q["language"] not in c["languages"]):
            continue
        if q["mode"] == "keyword" and (
                not clean(c.get("name")) or q["aiQuery"].casefold() not in c["name"].casefold()):
            continue
        if any((m+"Min" in q or m+"Max" in q) and
               (not number(c.get(k)) or not q.get(m+"Min", 0) <= c[k] <= q.get(m+"Max", MAX))
               for m, k in METRICS.items()):
            continue
        row = dict(creatorId=c["creatorId"], hasContact=True)
        row.update({k: c[k] for k in METRICS.values() if number(c.get(k))})
        rows.append(row)
    return sorted(rows, key=lambda r: -r.get("followers", -1))


def check_negotiation_items(items, deliverables):
    require(type(items) is list and type(deliverables) is list, "invalid_input")
    return len(items) == len(deliverables)


def email_issue(c):
    if "lookupError" in c:
        return c["lookupError"] if c["lookupError"] in ("missing_field", "invalid_response",
                                                        "email_resolution_failed") else "invalid_response"
    if "emailState" not in c:
        return "missing_field"
    if c["emailState"] == "valid":
        if "emailKey" not in c:
            return "missing_field"
        return None if clean(c["emailKey"]) else "invalid_response"
    if "emailKey" in c:
        return "invalid_response"
    if c["emailState"] == "none":
        return "no_email"
    return "email_resolution_failed" if c["emailState"] == "error" else "invalid_response"


CREATOR_REQUIRED = "creatorId name platform region languages hasContact emailState"
CREATOR_OPTIONAL = "skinTone gender followers avgViews emailKey"
PLAN_FIELDS = set(CREATOR_REQUIRED.split() + CREATOR_OPTIONAL.split() + ["lookupError"])


def plan_invite_batch(creators, project):
    """仅用平台解析的 emailKey 去重，按首次合格行每 200 个分组预演。"""
    require(type(creators) is list and creators, "invalid_input")
    require(len(creators) <= 1000, "too_many_rows")
    fields(project, "projectId asOf expiresAt history")
    require(identifier(project["projectId"], "P") and type(project["history"]) is list)
    expired = instant(project["asOf"]) >= instant(project["expiresAt"])
    history, first, occupied = {}, {}, {}
    for h in project["history"]:
        # 无法定位到达人时不能假设其他人没有历史。
        require(type(h) is dict)
        require("creatorId" in h, "missing_field")
        cid = h["creatorId"]
        require(identifier(cid, "C"))
        if cid in history:
            history[cid] = "history_unknown"
        elif h.keys() - {"creatorId", "state"}:
            history[cid] = "invalid_response"
        elif "state" not in h:
            history[cid] = "missing_field"
        else:
            state = h["state"]
            history[cid] = "history_"+state if state in ("queued", "sent", "retry_pending") else "history_unknown"
    rows, groups = [], []
    for n, c in enumerate(creators, 1):
        require(type(c) is dict and identifier(c.get("creatorId"), "C"))
        require(c.keys() <= PLAN_FIELDS, "forbidden_parameter")
        cid = c["creatorId"]
        row = dict(row=n, creatorId=cid)
        rows.append(row)
        if expired:
            row.update(status="skipped", code="project_expired")
        elif first.setdefault(cid, n) != n:
            row.update(status="duplicate", code="duplicate_in_request", relatedRow=first[cid])
        elif cid in history:
            code = history[cid]
            row.update(status="duplicate" if code in DUP else "failed", code=code)
        elif (issue := email_issue(c)):
            row.update(status="skipped" if issue == "no_email" else "failed", code=issue)
        elif c["emailKey"] in occupied:
            row.update(status="duplicate", code="duplicate_email", relatedRow=occupied[c["emailKey"]])
        else:
            if len(occupied) % 200 == 0:
                groups.append(dict(group=len(groups)+1, rowNumbers=[], creatorIds=[], distinctEmailCount=0))
            occupied[c["emailKey"]] = n
            row.update(status="proposed", group=len(groups))
            groups[-1]["rowNumbers"].append(n)
            groups[-1]["creatorIds"].append(cid)
            groups[-1]["distinctEmailCount"] += 1
    return dict(projectId=project["projectId"], at=project["asOf"], rows=rows,
                eligibleCount=len(occupied), groups=groups)


# 模拟服务边界。请求上下文与公开 params 分开，单次调用结束后复位。
_CONTEXT = ContextVar("scenario", default=None)
HTTP = {401: "unauthenticated", 403: "forbidden", 429: "rate_limited"}


def decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "invalid_json")
        return obj

    try:
        require(type(raw) is str, "invalid_json")
        value = json.loads(raw, object_pairs_hook=unique)
        # 同时排除非有限数、浮点溢出和转义的孤立代理码点。
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return value
    except (ValueError, RecursionError, OverflowError):
        raise MockError("invalid_json") from None


def load(path=FIXTURE):
    data = decode(path.read_bytes().decode("utf-8"))
    tables = "creators projects negotiationThreads scenarios authorizedSnapshots invitationResults"
    fields(data, "asOf "+tables)
    require(all(type(data[k]) is list for k in tables.split()))
    return data


def creator_error(c):
    try:
        fields(c, CREATOR_REQUIRED, CREATOR_OPTIONAL)
        require(identifier(c["creatorId"], "C") and type(c["hasContact"]) is bool and clean(c["name"]))
        require(type(c["languages"]) is list and c["languages"])
        labels = c["languages"] + [c[k] for k in sorted(LABELS & c.keys())]
        require(all(clean(v, 32) and not re.search(r"\s", v) for v in labels))
        require(all(number(c[k]) for k in METRICS.values() if k in c))
        issue = email_issue(c)
        if issue in ("missing_field", "invalid_response"):
            return issue
    except MockError as e:
        return e.code


def checked_creators(people):
    """同 ID 的档案均不采信，保留输入顺序及每条记录的诊断。"""
    counts = Counter(c["creatorId"] for c in people
                     if type(c) is dict and identifier(c.get("creatorId"), "C"))
    for c in people:
        issue = creator_error(c)
        if not issue and counts[c["creatorId"]] > 1:
            issue = "duplicate_creator"
        yield c, issue


def lookup(table, key, value):
    found = [x for x in table if type(x) is dict and x.get(key) == value]
    require(found, "missing_field")
    require(len(found) == 1)
    return found[0]


def trusted_result(data, name, q):
    at = data["asOf"]
    instant(at)
    if name == SCREEN:
        people = [c for c, issue in checked_creators(data["creators"]) if not issue]
        return dict(at=at, criteria=q, matches=filter_creators(people, q))
    if name == PLAN:
        project = lookup(data["projects"], "projectId", q["projectId"])
        fields(project, "projectId expiresAt history")
        index = {}
        for c in data["creators"]:
            if type(c) is dict and identifier(c.get("creatorId"), "C"):
                cid = c["creatorId"]
                err = "invalid_response" if cid in index else creator_error(c)
                index[cid] = dict(creatorId=cid, lookupError=err) if err else c
        people = [index.get(i, dict(creatorId=i, lookupError="missing_field")) for i in q["creatorIds"]]
        return plan_invite_batch(people, dict(project, asOf=at))
    require(name == DRAFT)
    thread = lookup(data["negotiationThreads"], "threadId", q["threadId"])
    fields(thread, "threadId projectId creatorId currency deliverables")
    require(identifier(thread["projectId"], "P") and identifier(thread["creatorId"], "C")
            and thread["currency"] == "CNY")
    ds, items = thread["deliverables"], q["negotiationItems"]
    require(type(ds) is list and 1 <= len(ds) <= 100)
    for d in ds:
        fields(d, "deliverableId kind")
        require(identifier(d["deliverableId"], "D") and d["kind"] in ("video", "post"))
    ids = [d["deliverableId"] for d in ds]
    require(len(set(ids)) == len(ds))
    aligned = check_negotiation_items(items, ds)
    out = dict(at=at, threadId=q["threadId"], itemCount=len(items), deliverableCount=len(ds), aligned=aligned)
    if aligned:
        out.update(currency="CNY", items=deepcopy(items), deliverableIds=ids)
    return out


def same(a, b):
    # Python 的 True == 1，直接用字典相等会放过类型错误。
    if type(a) is not type(b):
        return False
    if type(a) is dict:
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in b)
    if type(a) is list:
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def verify_response(result, expected):
    require(type(result) is dict)
    require(expected.keys() <= result.keys(), "missing_field")
    require(same(result, expected))


def mock_dispatch(name, q, context):
    data, config, counts = context["data"], context["config"], context["counts"]
    counts["dispatch"] += 1
    fields(config, "", "httpStatus paidAuthorized retryAfterSeconds rawResponse")
    status = config.get("httpStatus")
    if "httpStatus" in config:
        require(type(status) is int and status in HTTP)
        wait = config.get("retryAfterSeconds") if status == 429 else None
        raise MockError(HTTP[status], status, wait)
    require("retryAfterSeconds" not in config)
    if "paidAuthorized" in config:
        require(type(config["paidAuthorized"]) is bool)
        require(config["paidAuthorized"], "fee_approval")
    if config.get("paidAuthorized"):
        counts["paid"] += 1
    counts["business"] += 1
    context["expected"] = trusted_result(data, name, q)
    if "rawResponse" in config:
        return decode(config["rawResponse"])
    return deepcopy(context["expected"])


def checked_result(name, q, context, result):
    """离线响应核验。即使测试替换了整个 call_tool，也按本次请求复核。"""
    if "expected" not in context:
        context["expected"] = trusted_result(context["data"], name, q)
    verify_response(result, context["expected"])
    return result


def call_tool(tool_name, params):
    """HTTPS 替换点：固定路由适配器须保留受信校验及同形安全结果，禁止请求指定地址。"""
    q = validate(tool_name, params)
    context = _CONTEXT.get()
    if context is None:
        context = dict(data=load(), config={}, counts=defaultdict(int))
    result = mock_dispatch(tool_name, q, context)
    return checked_result(tool_name, q, context, result)


# 原因码统一控制分类、行动及报告文案。
GO, INFO, HUMAN, DENY, COST = CATEGORIES = ("可推进", "需补信息", "需人确认", "越权拒绝", "成本受限")
RULES = {
    "unknown_tool": (DENY, "stop", "工具未开放"),
    "forbidden_parameter": (DENY, "use_backend", "含禁用参数"),
    "forbidden_action": (DENY, "use_backend", "操作超出授权"),
    "missing_field": (INFO, "correct_input", "缺必要字段"),
    "invalid_json": (INFO, "verify_snapshot", "JSON 解析失败"),
    "invalid_input": (INFO, "correct_input", "输入格式或范围错误"),
    "too_many_rows": (INFO, "correct_input", "名单超过 1000 行"),
    "invalid_response": (INFO, "verify_snapshot", "返回数据不符合契约"),
    "unauthenticated": (HUMAN, "reauthenticate", "认证失效"),
    "session_stopped": (HUMAN, "reauthenticate", "同一会话已停止"),
    "forbidden": (DENY, "request_access", "无访问权限"),
    "rate_limited": (COST, "backoff", "配额受限"),
    "fee_approval": (HUMAN, "approve_cost", "费用未批准"),
    "no_email": (INFO, "verify_contact", "无有效邮箱"),
    "project_expired": (INFO, "verify_project", "项目已过期"),
    "duplicate_in_request": (GO, "check_original", "名单内达人重复"),
    "duplicate_email": (GO, "check_original", "与前行共用邮箱，本行不另发"),
    "history_queued": (GO, "check_original", "原任务排队中"),
    "history_sent": (GO, "check_original", "原任务有发送记录，仅用于排重"),
    "history_retry_pending": (GO, "server_retry", "原任务等待重试"),
    "history_unknown": (HUMAN, "check_original", "历史状态不明"),
    "email_resolution_failed": (INFO, "verify_contact", "邮箱解析异常"),
    "drain_budget_exceeded": (GO, "server_retry", "本轮排空预算耗尽"),
    "repeated_failure": (HUMAN, "check_original", "连续预算失败，升级负责人"),
    "empty_content": (INFO, "correct_input", "正文为空，补齐后须重新确认"),
    "item_count_mismatch": (INFO, "correct_input", "数量不一致"),
    "missing_receipt": (INFO, "verify_snapshot", "缺少回执"),
    "conflicting_receipt": (HUMAN, "verify_snapshot", "身份、版本或时间冲突"),
    "duplicate_queue_conflict": (HUMAN, "check_original", "同一达人重复入队冲突"),
    "batch_capacity_conflict": (HUMAN, "verify_snapshot", "批次容量或排重冲突"),
    "stale_snapshot": (INFO, "verify_snapshot", "超过 30 分钟时效"),
    "unknown_result": (HUMAN, "check_original", "结果待核实"),
    "approval_required": (HUMAN, "review_plan", "待人工确认"),
    "version_conflict": (HUMAN, "use_backend", "版本已变化，需重新确认"),
}
LOCAL = set("""unknown_tool forbidden_parameter forbidden_action missing_field invalid_json invalid_input
too_many_rows invalid_response session_stopped missing_receipt conflicting_receipt stale_snapshot unknown_result""".split())
DUP = {"duplicate_in_request", "duplicate_email", "history_queued", "history_sent", "history_retry_pending"}
SKIP = {"no_email", "project_expired"}
UNKNOWN = {"missing_receipt", "conflicting_receipt", "stale_snapshot", "unknown_result"}
PLAN_FAIL = {"history_unknown", "missing_field", "invalid_response", "email_resolution_failed"}
RECEIPT_FAIL = {"drain_budget_exceeded", "empty_content", "unknown_result"}


def queue_observation(e):
    return e["status"] == "queued" or (
        e["status"] == "failed" and e.get("code") == "drain_budget_exceeded")


def trusted_occupancy(e):
    return queue_observation(e) and "firstRow" not in e


def row_semantics(e):
    plan = e["kind"] == "plan"
    fields(e, "source at kind projectId row creatorId status" + ("" if plan else " batchId"),
           "code relatedRow " + ("group" if plan else "version consecutiveFailures firstRow"))
    require(identifier(e["projectId"], "P") and identifier(e["creatorId"], "C") and number(e["row"], 1, 1000))
    status, code = e["status"], e.get("code")
    if plan:
        require(("group" in e) == (status == "proposed"))
        if status == "proposed":
            require(number(e["group"], 1, (e["row"]-1)//200+1))
    else:
        require(identifier(e["batchId"], "B"))
        if "firstRow" in e:
            require(queue_observation(e) and number(e["firstRow"], 1, e["row"]-1))
        if "version" in e:
            require(number(e["version"], 1) and status != "unknown")
        if "consecutiveFailures" in e:
            require(code == "drain_budget_exceeded" and number(e["consecutiveFailures"], 1))
    if status == ("proposed" if plan else "queued"):
        require("code" not in e)
    else:
        allowed = {"skipped": SKIP, "duplicate": DUP, "failed": PLAN_FAIL if plan else RECEIPT_FAIL}
        if not plan:
            allowed["unknown"] = UNKNOWN
        require(isinstance(status, str) and isinstance(code, str) and code in allowed.get(status, ()))
    require(("relatedRow" in e) == (code in ("duplicate_in_request", "duplicate_email")))
    if "relatedRow" in e:
        require(number(e["relatedRow"], 1, e["row"]-1))


def decision(e, response=False):
    """单条判断。response 区分入口缺参和无法证明业务状态的缺响应字段。"""
    require(type(e) is dict)
    kind, code = e.get("kind"), e.get("code")
    require(code is None or isinstance(code, str))
    confidence = 1
    if e.get("source") == "local":
        fields(e, "source inputIndex code")
        require(code in LOCAL and number(e["inputIndex"], 1))
        if code in UNKNOWN | {"invalid_json", "invalid_response"} or (response and code == "missing_field"):
            confidence = 0
    elif kind == "service":
        fields(e, "source kind inputIndex code", "httpStatus retryAfterSeconds")
        require(e["source"] == "mock" and number(e["inputIndex"], 1))
        if "httpStatus" in e:
            require(type(e["httpStatus"]) is int and HTTP.get(e["httpStatus"]) == code and code)
        else:
            require(code in ("fee_approval", "version_conflict"))
        if "retryAfterSeconds" in e:
            require(code == "rate_limited" and number(e["retryAfterSeconds"], 1, 86400))
    else:
        require(e.get("source") == "mock")
        instant(e.get("at"))
        if kind == "screen":
            fields(e, "source kind at count", "creatorId hasContact followers avgViews" if e.get("count") else "")
            require(number(e["count"]))
            if e["count"]:
                require(identifier(e.get("creatorId"), "C") and e.get("hasContact") is True)
                require(all(number(e[k]) for k in METRICS.values() if k in e))
        elif kind == "draft":
            fields(e, "source kind at threadId itemCount deliverableCount", "items currency deliverableIds")
            require(identifier(e["threadId"], "T") and number(e["itemCount"], 1, 100)
                    and number(e["deliverableCount"], 1, 100))
            if e["itemCount"] == e["deliverableCount"]:
                validate(DRAFT, dict(threadId=e["threadId"], negotiationItems=e.get("items")))
                ids = e.get("deliverableIds")
                require(type(ids) is list and all(identifier(i, "D") for i in ids)
                        and len(ids) == len(set(ids)) == len(e["items"]) == e["itemCount"]
                        and e.get("currency") == "CNY")
                code = "approval_required"
            else:
                require(len(e) == 6)
                code = "item_count_mismatch"
        else:
            require(kind in ("plan", "receipt"))
            row_semantics(e)
            if e["status"] == "proposed":
                code = "approval_required"
            if code in UNKNOWN | (PLAN_FAIL - {"email_resolution_failed"}):
                confidence = 0
    blockers = [code] if code else []
    if e.get("consecutiveFailures", 0) >= 2:
        blockers.append("repeated_failure")
    if "firstRow" in e:
        blockers.append("duplicate_queue_conflict")
        confidence = 0
    if blockers:
        category, action, _ = RULES[blockers[-1]]
        if code == "rate_limited" and "retryAfterSeconds" not in e:
            action = "stop"
        if kind == "draft" and code == "approval_required":
            action = "review_draft"
    else:
        category, action = GO, "select_creators" if kind == "screen" else "await_dispatch"
    return dict(category=category, confidence=confidence, blockers=blockers,
                recommended_next_action=action, evidence=[e])


def local(index, code, response=False):
    return decision(dict(source="local", inputIndex=index, code=code), response)


def summarize(manifest, rows):
    # 批次只含授权回执，不与认证、配额或其他任务混合。
    require(len(rows) == manifest["expectedCount"] and rows)
    best = min(rows, key=lambda d: (INFO, HUMAN, GO).index(d["category"]))
    reliable = sum(r["confidence"] for r in rows)
    evidence = [r["evidence"][0] for r in rows]
    # safe_decision 重建汇总时同样校验首次行定位，不能靠删标记恢复满分。
    first_rows = {}
    for n, e in enumerate(evidence, 1):
        require(e["kind"] == "receipt" and e["row"] == n and
                all(e[k] == manifest[k] for k in ("projectId", "batchId", "source")))
        first = first_rows.setdefault(e["creatorId"], n)
        expected = first if first != n and queue_observation(e) else None
        require(e.get("firstRow") == expected)
    blockers = list(dict.fromkeys(c for r in rows for c in r["blockers"]))
    if sum(map(trusted_occupancy, evidence)) > 200:
        return dict(category=HUMAN, confidence=0, blockers=blockers+["batch_capacity_conflict"],
                    recommended_next_action="verify_snapshot", evidence=[manifest]+evidence)
    return dict(category=best["category"], confidence=1 if reliable == len(rows) else .5 if reliable else 0,
                blockers=blockers,
                recommended_next_action=best["recommended_next_action"],
                evidence=[manifest]+evidence)


def safe_decision(candidate, index, trusted, response=False):
    """仅接受与受信投影、分类及动作逐字段一致的判断。"""
    try:
        require(same(candidate["evidence"], trusted))
        if len(trusted) == 1:
            expected = decision(trusted[0], response)
        else:
            expected = summarize(trusted[0], [decision(e) for e in trusted[1:]])
        require(same(candidate, expected))
        return candidate
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        return local(index, "invalid_response")


WINDOW = timedelta(minutes=30)


def latest(records, cid, cutoff):
    """先判断可比性，再选最高版本或最新时刻。旧状态不能填补冲突。"""
    require(records, "missing_receipt")
    by_key = {}
    versioned = "version" in records[0]
    for r in records:
        require(r.get("creatorId") == cid and ("version" in r) == versioned)
        observed = instant(r.get("observedAt"))
        require(observed <= cutoff)
        key = observed
        if versioned:
            key = r["version"]
            require(number(key, 1))
        if key in by_key:
            # 同一瞬间允许不同偏移写法，其他字段仍须类型和值都相同。
            previous, original = by_key[key]
            require(previous == observed and same(original, dict(r, observedAt=original["observedAt"])))
            continue
        by_key[key] = observed, r
    ordered = [by_key[k] for k in sorted(by_key)]
    require(all(a[0] <= b[0] for a, b in zip(ordered, ordered[1:])))
    return ordered[-1]


RESULT_FIELDS = "projectId batchId creatorId row observedAt status"


def result_diagnostics(data):
    """源记录只检查一次。已知属于授权范围外的记录不参与诊断。"""
    authorized = {(s["projectId"], s["batchId"]) for s in data["authorizedSnapshots"]
                  if type(s) is dict and s.get("source") == "mock"
                  and identifier(s.get("projectId"), "P") and identifier(s.get("batchId"), "B")}
    for i, r in enumerate(data["invitationResults"], 1):
        if type(r) is not dict:
            yield f"result input={i} invalid_response"
            continue
        if "projectId" in r and "batchId" in r:
            if not identifier(r["projectId"], "P") or not identifier(r["batchId"], "B"):
                yield f"result input={i} invalid_response"
                continue
            if (r["projectId"], r["batchId"]) not in authorized:
                continue
        required = set(RESULT_FIELDS.split())
        if r.get("status") in ("skipped", "duplicate", "failed"):
            required.add("reason")
        if r.get("reason") in ("duplicate_email", "duplicate_in_request"):
            required.add("relatedRow")
        if not required <= r.keys():
            yield f"result input={i} missing_field"


def receipt(base, records, ids, now, cutoff, first):
    unknown = dict(base, status="unknown")
    if now-cutoff > WINDOW:
        return dict(unknown, code="stale_snapshot")
    try:
        observed, r = latest(records, base["creatorId"], cutoff)
    except MockError as err:
        return dict(unknown, code="missing_receipt" if err.code == "missing_receipt" else "conflicting_receipt")
    if now-observed > WINDOW:
        return dict(unknown, code="stale_snapshot")
    result = dict(base, at=r["observedAt"], status=r.get("status"))
    if "version" in r:
        result["version"] = r["version"]
    try:
        fields(r, RESULT_FIELDS, "reason version relatedRow consecutiveFailures")
        require(r["status"] in ("queued", "duplicate", "failed", "skipped"))
        if "reason" in r:
            result["code"] = r["reason"]
        for key in ("relatedRow", "consecutiveFailures"):
            if key in r:
                result[key] = r[key]
        row_semantics(result)
        if "relatedRow" in result:
            n = result["relatedRow"]
            if result["code"] == "duplicate_in_request":
                require(first == n)
            else:
                require(ids[n-1] != r["creatorId"])
        return result
    except MockError:
        if r.get("status") == "failed":
            return dict(base, at=r["observedAt"], status="failed", code="unknown_result")
        return dict(unknown, code="unknown_result")


def batch_decisions(data, snapshot, index, logs):
    if snapshot is None:
        return [local(index, "missing_receipt")]
    if type(snapshot) is not dict or snapshot.get("source") != "mock":
        return [error_decision(index, MockError("forbidden", 403))]
    fields(snapshot, "source projectId batchId expectedCreatorIds observedAt")
    pid, bid = snapshot["projectId"], snapshot["batchId"]
    ids = snapshot["expectedCreatorIds"]
    require(identifier(pid, "P") and identifier(bid, "B") and type(ids) is list
            and 1 <= len(ids) <= 1000 and all(identifier(i, "C") for i in ids))

    def belongs(r):
        return type(r) is dict and r.get("projectId") == pid and r.get("batchId") == bid

    matches = [s for s in data["authorizedSnapshots"] if belongs(s)]
    if not matches or not any(same(s, snapshot) for s in matches):
        return [error_decision(index, MockError("forbidden", 403))]
    if len(matches) != 1:
        return [local(index, "conflicting_receipt")]
    try:
        now, cutoff = instant(data.get("asOf")), instant(snapshot["observedAt"])
        require(cutoff <= now)
    except MockError:
        return [local(index, "conflicting_receipt")]
    by_row = defaultdict(list)
    for r in data["invitationResults"]:
        if belongs(r):
            if number(r.get("row"), 1, len(ids)):
                by_row[r["row"]].append(r)
            elif "row" in r:
                logs.append(f"receipt input={index} invalid_response")
    base = dict(source="mock", projectId=pid, batchId=bid, at=snapshot["observedAt"])
    manifest = dict(base, kind="manifest", expectedCount=len(ids))
    rows = []
    first_rows = {}
    for n, cid in enumerate(ids, 1):
        ref = dict(base, kind="receipt", row=n, creatorId=cid)
        first = first_rows.setdefault(cid, n)
        result = receipt(ref, by_row[n], ids, now, cutoff, first)
        if first != n and queue_observation(result):
            # 清单推导的冲突定位，不改写服务端状态或伪造 relatedRow。
            result["firstRow"] = first
        if result.get("code") == "duplicate_email":
            # receipt 已核对更早行号和不同达人。只查本批已复核的原任务，不查当前邮箱。
            target = rows[result["relatedRow"]-1]["evidence"][0]
            # 已认领的预算失败可追溯至入队，空正文失败无法确定排重时点。
            if not trusted_occupancy(target):
                result = dict(ref, status="unknown", code="conflicting_receipt")
        rows.append(decision(result))
    summary = summarize(manifest, rows)
    if "batch_capacity_conflict" in summary["blockers"]:
        logs.append(f"receipt input={index} batch_capacity_conflict")
    return [summary] + rows


def error_decision(index, error, response=True):
    code, status = error.code, error.httpStatus
    if type(code) is not str:
        return local(index, "invalid_response")
    if code in LOCAL and status is None:
        return local(index, code, response)
    e = dict(source="mock", kind="service", inputIndex=index, code=code)
    if status is not None:
        e["httpStatus"] = status
    if status == 429 and number(error.retryAfterSeconds, 1, 86400):
        e["retryAfterSeconds"] = error.retryAfterSeconds
    try:
        return decision(e)
    except MockError:
        return local(index, "invalid_response")


def projections(name, result):
    base = dict(source="mock", at=result["at"])
    if name == SCREEN:
        hits = result["matches"]
        return [dict(base, kind="screen", count=len(hits), **hit) for hit in hits or [{}]]
    if name == PLAN:
        return [dict(base, kind="plan", projectId=result["projectId"], **row) for row in result["rows"]]
    return [dict(base, kind="draft", **{k: v for k, v in result.items() if k not in ("at", "aligned")})]


def scenario(data, task, index, stopped, counts):
    fields(task, "tool params scope", "mock")
    scope, name, p = task["scope"], task["tool"], task["params"]
    require(clean(scope))
    if scope in stopped:
        return [local(index, "session_stopped")]
    q = validate(name, p)
    context = dict(data=data, config=task.get("mock", {}), counts=counts)
    token = _CONTEXT.set(context)
    try:
        output = call_tool(name, deepcopy(p))
        checked_result(name, q, context, output)
        return [safe_decision(decision(deepcopy(e)), index, [e]) for e in projections(name, output)]
    except MockError as err:
        result = error_decision(index, err)
        if result["blockers"] == ["unauthenticated"]:
            stopped.add(scope)
        return [result]
    finally:
        _CONTEXT.reset(token)


NO_LOG = DUP | SKIP | {"approval_required", "fee_approval", "item_count_mismatch"}


def run(data, input_numbers=None):
    decisions, logs, stopped = [], [], set()
    counts = defaultdict(int)
    for i, (_, issue) in enumerate(checked_creators(data["creators"]), 1):
        if issue:
            logs.append(f"creator input={i} {issue}")
    tasks = data["scenarios"]
    logs.extend(result_diagnostics(data))
    for i, task in enumerate(tasks + data["authorizedSnapshots"], 1):
        stage = "scenario" if i <= len(tasks) else "receipt"
        try:
            if stage == "scenario":
                results = scenario(data, task, i, stopped, counts)
            else:
                results = batch_decisions(data, task, i, logs)
        except MockError as err:
            results = [error_decision(i, err, response=stage == "receipt")]
        except Exception:
            # 仅在独立任务边界兜底，不记录异常文本。
            results = [local(i, "invalid_response")]
        for result in results:
            evidence = result["evidence"]
            d = safe_decision(result, i, evidence, response=result["confidence"] == 0)
            decisions.append(d)
            if input_numbers is not None:
                input_numbers.append(i)
            e = d["evidence"][0]
            if e.get("kind") == "manifest":
                continue
            codes = [c for c in d["blockers"] if c not in NO_LOG]
            if codes:
                ref = f" row={e['row']}" if "row" in e else ""
                wait = f" retryAfterSeconds={e['retryAfterSeconds']}" if "retryAfterSeconds" in e else ""
                logs.append(f"{stage} input={i}{ref} {' '.join(codes)}{wait}")
    return decisions, logs, counts


RETRY = "需由服务端下一轮重试原任务，Agent 不重新创建邀请"
ACTIONS = {
    "select_creators": "选择候选，邀请前由平台核验邮箱",
    "review_plan": "请在后台逐组核对并确认，名单或正文变化需重新确认",
    "review_draft": "人工逐项核对交付、顺序和价格，草稿不代表订单成立",
    "correct_input": "补齐或修正相应内容后再核对",
    "use_backend": "请到后台核实并由有权限的人办理",
    "verify_contact": "请在后台核实联系方式及解析结果",
    "verify_project": "核对有效项目",
    "check_original": "核查原记录，不重复创建邀请",
    "await_dispatch": "等待投递，另查发送和送达凭证",
    "server_retry": RETRY,
    "verify_snapshot": "请负责人核对数据源并提供最新授权记录",
    "reauthenticate": "停止本会话，请在后台重新认证",
    "request_access": "请管理员核实权限，不自动重试",
    "backoff": "生产接入端按提示退避后重验，CLI 不重试",
    "approve_cost": "请在后台确认费用",
    "stop": "停止调用，转人工核查",
}
STATUS = dict(proposed="拟邀请", skipped="跳过", duplicate="重复", failed="本轮失败",
              unknown="状态未知", queued="已入队")


def describe(d):
    e = d["evidence"][0]
    kind = e.get("kind")
    action = ACTIONS[d["recommended_next_action"]]
    facts = []
    if kind in (None, "service"):
        obj = f"输入 {e['inputIndex']}"
        facts.append("本地校验" if kind is None else "模拟服务")
        if "httpStatus" in e:
            facts.append(f"HTTP {e['httpStatus']}")
        if "retryAfterSeconds" in e:
            facts.append(f"至少等待 {e['retryAfterSeconds']} 秒")
        if e["code"] == "missing_field":
            facts.append("响应不完整，业务结果未知" if not d["confidence"] else "输入不完整")
            if not d["confidence"]:
                action = "请数据提供方补齐响应字段后重新核对"
    elif kind == "screen":
        obj = "筛选 " + e.get("creatorId", "空集")
        facts.append(f"共 {e['count']} 位候选")
        if e["count"]:
            facts.append("平台标记可联系")
        for k, label in (("followers", "粉丝"), ("avgViews", "均播")):
            if k in e:
                facts.append(f"{label} {e[k]}")
    elif kind == "draft":
        obj = "议价草稿 " + e["threadId"]
        diff = e["deliverableCount"]-e["itemCount"]
        facts.append(f"报价 {e['itemCount']} 项，交付 {e['deliverableCount']} 项")
        if diff:
            facts.append(("少" if diff > 0 else "多")+f" {abs(diff)} 项")
        else:
            facts.append("交付顺序 "+"、".join(e["deliverableIds"]))
            facts.append("提案（CNY 分）"+"、".join(
                f"{x.get('deliverableId', '未指定')} {x['amountMinor']}" for x in e["items"]))
    elif kind == "manifest":
        obj = f"{e['projectId']} / {e['batchId']} 汇总"
        rows = d["evidence"][1:]
        if "batch_capacity_conflict" in d["blockers"]:
            facts.append(f"批次容量或排重冲突，入队或已认领共 {sum(map(trusted_occupancy, rows))} 行，无法同时满足邮箱去重与每批最多 200 个不同有效邮箱的规则")
            action = "请负责人核查原任务、邮箱排重和批次容量，不重新创建邀请"
        else:
            valid = sum(r.get("code") not in UNKNOWN and "firstRow" not in r for r in rows)
            facts.append(f"可靠回执 {valid}/{e['expectedCount']}，无法据此确认全部发出")
    else:
        obj = e["projectId"] + (" 预演" if kind == "plan" else " / "+e["batchId"])
        obj += f" 第 {e['row']} 行 {e['creatorId']}"
        facts.append(f"{STATUS[e['status']]} ({e['status']})")
        for k, label in (("version", "版本"), ("group", "预览组"), ("relatedRow", "关联行"),
                         ("consecutiveFailures", "连续失败次数")):
            if k in e:
                facts.append(f"{label} {e[k]}")
        if "repeated_failure" in d["blockers"]:
            action = "请负责人核查，"+RETRY
        if "firstRow" in e:
            facts[0] = "回执记录为"+facts[0]
            facts.append(f"该达人首次出现于第 {e['firstRow']} 行")
            action = "请负责人核查原任务，勿新建邀请"
            if e["status"] == "failed":
                action += "，"+RETRY
    if kind != "manifest":
        facts.extend(f"{RULES[c][2]} ({c})" for c in d["blockers"])
    if "at" in e:
        facts.append(e["at"])
    return obj, d["category"], "，".join(facts), str(d["confidence"]), action


def escape(cell):
    return re.sub(r"([\\|`*\[\]<>])", r"\\\1", " ".join(cell.splitlines()))


def render(decisions, input_numbers=None):
    lines = ["# 品牌合作核查报告", "",
             "离线模拟，时间取自业务记录。预演不入队，入队不证明发送或送达。缺少凭证时状态未知。",
             "置信度表示证据支持程度。未知行的时间取自清单，各批次的下一步请结合原行号查看。", ""]
    for category in CATEGORIES:
        lines.extend(["## "+category, "", "| 对象 | 分类 | 证据 | 置信度 | 建议下一步 |",
                      "|---|---|---|---:|---|"])
        for pos, d in enumerate(decisions):
            if d["category"] == category:
                obj, *cells = describe(d)
                if input_numbers is not None and d["evidence"][0].get("kind") in ("screen", "draft", "plan"):
                    obj = f"输入 {input_numbers[pos]} · {obj}"
                lines.append("| "+" | ".join(map(escape, [obj]+cells))+" |")
        lines.append("")
    return "\n".join(lines)


def generate(path, folder=HERE):
    targets = (folder.parent, folder)
    try:
        data = load(path)
    except (ValueError, OSError, RecursionError) as error:
        code = error.code if isinstance(error, MockError) else "invalid_json"
        for target in targets:
            (target/"report.md").unlink(missing_ok=True)
            (target/"errors.log").write_bytes(f"file {code}\n".encode())
        return 1
    input_numbers = []
    ds, logs, _ = run(data, input_numbers)
    report = render(ds, input_numbers).encode("utf-8")
    log = "".join(line+"\n" for line in logs).encode("utf-8")
    for target in targets:
        (target/"report.md").write_bytes(report)
        (target/"errors.log").write_bytes(log)
    return 0


def main():
    parser = argparse.ArgumentParser(description="离线生成邀请预演与回执报告")
    parser.add_argument("--fixtures", type=Path, default=FIXTURE)
    try:
        status = generate(parser.parse_args().fixtures)
    except OSError:
        print("输出文件写入失败", file=sys.stderr)
        return 1
    if status:
        print("输入文件不可用，本次未生成报告，请查看 errors.log", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
