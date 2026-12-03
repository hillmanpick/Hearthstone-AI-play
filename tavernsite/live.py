import base64
import io
import json
from time import monotonic
from dataclasses import dataclass, field, replace
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from PIL import Image, ImageDraw

from tavern_agent import Endpoint, NoRedirect
from .recruit import MOVES, Option, anonymous_card, card_label, int_field, RACE_WORDS
from .tactics import read_advice
from .api_protocols import base_url, headers as auth_headers, model_ids, normalize_reply, request_body


class RetryableVisionError(ValueError):
    pass


_LOW_REASONING_SUPPORT = {}


def relay_base(value):
    return value.strip().rstrip("/").removesuffix("/models")


def list_models(base, key, protocol="chat"):
    auth = Endpoint.make(relay_base(base), "model-list", key, 256, protocol)
    url = base_url(auth) + "/models"
    headers = auth_headers(auth)
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=10) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("模型列表过大。")
    except HTTPError as exc:
        status = exc.code
        exc.close()
        hint = {401: "检查 API Key。", 403: "检查 Key 权限。", 404: "中转站可能没有开放 /models，可手动填模型 ID。"}
        raise ValueError(f"模型列表返回 HTTP {status}。{hint.get(status, '')}") from None
    except (URLError, OSError):
        raise ValueError("模型列表连接失败或超时。") from None
    try:
        data = json.loads(raw)
        ids = model_ids(data, protocol)
    except (ValueError, TypeError, KeyError):
        raise ValueError("接口没有返回可用模型列表，可手动填写模型 ID。") from None
    if not ids:
        raise ValueError("中转站返回了空模型列表。")
    return ids


@dataclass(frozen=True)
class Move:
    phase: str
    action: str
    point: tuple[int, int] | None
    destination: tuple[int, int] | None
    reason: str
    placement: int | None = None
    rating: int | None = None
    choice: str | None = None
    follow_up: tuple[tuple[int, int], tuple[int, int]] | None = None
    board_info: dict = field(default_factory=dict)
    recruit_state: dict = field(default_factory=dict)
    options: tuple[Option, ...] = ()
    advice: object = None
    parse_diagnostics: tuple[str, ...] = ()
    gameplay_kind: str = ""


DRAG_KINDS = {"buy", "sell", "play", "position", "magnetize", "spell"}
BOB_SELL_TARGET = (500, 160)
OWN_HAND_TARGET = (500, 900)


def move_for_option(option, reason, follow_up=None):
    """A purchase or sale is always a hold-drag-release, never a click fallback."""
    if option.kind in DRAG_KINDS and (option.destination is None or option.point == option.destination):
        raise ValueError("拖拽操作缺少有效终点，必须重新读取坐标")
    destination = OWN_HAND_TARGET if option.kind == "buy" else BOB_SELL_TARGET if option.kind == "sell" else option.destination
    action = ("hover" if option.kind == "inspect" else
              "targeted" if option.kind == "power" and option.destination else
              "drag" if destination else "click")
    return Move("recruit", action, option.point, destination, reason,
                follow_up=follow_up, gameplay_kind=option.kind)


def recruit_options(data, state=None):
    result = []
    for observation_id, item in enumerate(data[:48] if isinstance(data, list) else []):
        if not isinstance(item, dict):
            continue
        kind, name = (item.get(key) for key in ("kind", "name"))
        cost = int_field(item, "cost", 0, 30)
        if (not isinstance(kind, str) or kind not in MOVES or name is not None and not isinstance(name, str)
                or item.get("costs_health") is True
                or item.get("available") is False
                or (item.get("cost") is not None and cost is None)):
            continue
        try:
            point = read_point(item["point"], 970 if kind in ("play", "spell", "inspect", "magnetize") else 860)
            destination = read_point(item["destination"], 925) if (
                kind in ("buy", "play", "sell", "position", "magnetize") or
                kind == "power" and item.get("destination") is not None or
                kind in ("spell", "activate") and item.get("destination") is not None
            ) else None
            if kind == "buy" and not (150 <= point[1] <= 550 and 680 <= destination[1] <= 925
                                       and 350 <= destination[0] <= 650 and destination[1] >= point[1] + 100):
                continue
            if kind == "play" and not (point[1] >= 720 and 460 <= destination[1] <= 690):
                continue
            if kind == "magnetize" and not (point[1] >= 720 and 460 <= destination[1] <= 690):
                continue
            if kind == "spell" and point[1] < 720:
                continue
            if kind == "spell" and destination is None:
                continue
            if kind in ("sell", "position") and not 450 <= point[1] <= 700:
                continue
            if kind == "position" and not 450 <= destination[1] <= 700:
                continue
            if kind == "sell" and not (150 <= point[0] <= 850 and 430 <= point[1] <= 700):
                continue
        except (KeyError, ValueError):
            continue
        if kind == "sell":
            # The tavern keeper portrait is top-center of the client viewport.
            # Never trust an arbitrary upper-screen destination for a sale.
            destination = BOB_SELL_TARGET
        elif kind == "buy":
            # Bought minions go into the player's hand, not onto the battlefield.
            destination = OWN_HAND_TARGET
        src, dst = (item.get(key) for key in ("from_slot", "to_slot"))
        src = item.get("shop_slot") if kind == "buy" and src is None else src
        src = src if type(src) is int and 0 <= src < (10 if kind in ("play", "spell", "magnetize") else 8 if kind == "buy" else 7) else None
        dst = dst if type(dst) is int and 0 <= dst < 7 else None
        target = item.get("target_name")
        choice = item.get("choice_type")
        text = item.get("text")
        races = item.get("races")
        races = tuple(race for race in races if isinstance(race, str) and race in (*RACE_WORDS, "ALL")) if isinstance(races, list) else ()
        anonymous = not isinstance(name, str) or not name.strip()
        if anonymous and kind in ("buy", "play", "magnetize"):
            if (item.get("card_kind") != "minion" or int_field(item, "atk", 0, 1000000) is None or
                    int_field(item, "hp", 1, 1000000) is None or cost is None):
                continue
            zone = "shop" if kind == "buy" else "hand"
            values = state.get(zone) if isinstance(state, dict) else None
            if src is None and isinstance(values, list):
                matches = [index for index, unit in enumerate(values) if isinstance(unit, dict) and
                           int_field(unit, "atk", 0, 1000000) == int_field(item, "atk", 0, 1000000) and
                           int_field(unit, "hp", 1, 1000000) == int_field(item, "hp", 1, 1000000)]
                src = matches[0] if len(matches) == 1 else None
            value = anonymous_card(item, zone, src) if src is not None else None
            name = card_label(value) if value else f"未识别{zone}牌@{point[0]},{point[1]}"
            if isinstance(values, list) and src is not None and src < len(values):
                name = card_label(anonymous_card(values[src], zone, src)) or name
        name = name or ""
        result.append(Option(kind, point, destination, name.strip()[:100], cost, src, dst,
                             target.strip()[:100] if isinstance(target, str) else "",
                             choice if choice in ("discover", "confirm") else "",
                             item.get("card_kind") if item.get("card_kind") in ("minion", "spell", "hero_power") else "",
                             int_field(item, "atk", 0, 1_000_000), int_field(item, "hp", 1, 1_000_000),
                             races, item.get("available", True) is True,
                             text[:1500] if isinstance(text, str) else "", int_field(item, "tier", 1, 7), observation_id,
                             anonymous and kind in ("buy", "play", "magnetize")))
    return tuple(result)


def parse_move(reply, allow_queue):
    content = reply.strip()
    if content.startswith("```") and content.endswith("```"):
        content = content.partition("\n")[2].removesuffix("```").strip()
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        raise RetryableVisionError("视觉模型回包不是完整 JSON。") from None
    try:
        phase, action = data["phase"], data["action"]
        if phase not in ("home", "lobby", "queue", "choose", "recruit", "combat", "result", "unknown"):
            raise ValueError
        if action not in ("wait", "click", "drag", "hover", "done"):
            raise ValueError
        valid = {"home": ("wait", "click") if allow_queue else ("wait",),
                 "lobby": ("wait", "click") if allow_queue else ("wait",),
                 "queue": ("wait",), "choose": ("wait", "click"),
                 "recruit": ("wait", "click", "drag", "hover"), "combat": ("wait",),
                 "result": ("done", "wait"), "unknown": ("wait",)}
        if action not in valid[phase]:
            raise ValueError
        choice = data.get("choice")
        if phase == "choose" and action == "click":
            if choice not in ("hero", "confirm", "free_option"):
                raise ValueError("选英雄动作缺少类型。")
        else:
            choice = None
        point = read_point(data["point"], 970 if action in ("drag", "hover") else 860) if action in ("click", "drag", "hover") else None
        end = read_point(data["destination"], 925) if action == "drag" else None
        reason = data.get("reason", "")
        if phase == "lobby" and point and not (700 <= point[0] <= 835 and 720 <= point[1] <= 850):
            raise ValueError
        rank = data.get("placement") if phase == "result" else None
        rating = data.get("rating") if phase == "result" else None
        rank = rank if type(rank) is int and 1 <= rank <= 8 else None
        rating = rating if type(rating) is int and 0 <= rating <= 100000 else None
        follow_up = None
        extra = data.get("buy_then_play")
        if phase == "recruit" and action == "drag" and isinstance(extra, dict) and extra.get("empty_hand") is True:
            try:
                source = read_point(extra["source"], 970)
                target = read_point(extra["target"], 700)
                if source[1] >= 760 and 450 <= target[1] <= 700 and 240 <= point[1] <= 480:
                    follow_up = (source, target)
            except (ValueError, KeyError):
                pass
        info = data.get("board")
        state = data.get("recruit")
        options = recruit_options(data.get("options"), state)
        if phase == "recruit" and isinstance(state, dict):
            recovered = []
            for zone, kind in (("shop", "buy"), ("hand", "play")):
                values = state.get(zone)
                for slot, item in enumerate(values[:10] if isinstance(values, list) else []):
                    if (not isinstance(item, dict) or item.get("available") is not True or
                            item.get("card_kind") != "minion"):
                        continue
                    candidate = {**item, "kind": kind, "from_slot": slot}
                    parsed = recruit_options([candidate], state)
                    if parsed and not any(option.kind == kind and option.point == parsed[0].point for option in options):
                        recovered.append(replace(parsed[0], observation_id=48 + len(recovered)))
            options = (*options, *recovered)
        raw_options = data.get("options")
        diagnostics = ()
        if phase == "recruit" and isinstance(raw_options, list):
            accepted = {option.observation_id for option in options}
            rejected = [f"#{index} {str(item.get('kind', 'unknown'))[:20]}：坐标/类型/费用/可用状态未通过校验"
                        for index, item in enumerate(raw_options[:48]) if isinstance(item, dict) and index not in accepted]
            diagnostics = tuple(rejected[:12])
        return Move(phase, action, point, end, reason[:120] if isinstance(reason, str) else "",
                    rank, rating, choice, follow_up, info if isinstance(info, dict) else {},
                    state if isinstance(state, dict) else {}, options, read_advice(data.get("tactics"), options), diagnostics)
    except (AttributeError, TypeError, ValueError, IndexError, KeyError):
        raise RetryableVisionError("视觉模型返回的动作格式无效。") from None


def read_point(value, bottom):
    # Exclude the sidebars, title bar and lower client controls from gameplay input.
    if (not isinstance(value, list) or len(value) != 2 or any(type(part) is not int for part in value)
            or not 100 <= value[0] <= 900 or not 75 <= value[1] <= bottom):
        raise ValueError
    return tuple(value)


def request_move(endpoint, image, goal, recent_actions, allow_queue, opponent_memory="", estimate="", plan="", recovery="", rules=""):
    from .catalog import status as catalog_status
    data_url = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
    from .vision_prompt import INSTRUCTIONS
    instructions = INSTRUCTIONS
    if not allow_queue:
        instructions += "若画面是主菜单或大厅，必须返回 wait。"
    context = f"当前目标：{goal}。最近发出的操作：{recent_actions}"
    version = catalog_status()
    context += "\n版本核对：" + version["text"]
    if not version["simulation_compatible"]:
        context += "。旧机制引擎未兼容当前牌库，不要引用旧版胜率。新牌的使命、坚韧等规则要按实际牌面识别，未知效果先列 inspect 读牌，不按旧赛季效果猜测。"
    if opponent_memory:
        context += f"\n对手历史阵容（可能已变化）：\n{opponent_memory}"
    if estimate:
        context += f"\n上次本地估算（只在双方阵容未变时适用）：{estimate}"
    if plan:
        context += f"\n当前策略：{plan}"
    if recovery:
        context += f"\n上次未能执行，需要重点补读：{recovery}。请重新查看本帧，补齐必要字段，并枚举所有能买或能出的随从。"
    if rules:
        context += "\n上次观察到的牌面、增益和计数（本帧优先，标为 stale 的字段需重读）：" + rules
    reply = request_image(endpoint, data_url, instructions, context)
    content = reply["choices"][0]["message"]["content"]
    move = parse_move(content, allow_queue)
    usage = reply.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    tokens = tuple(usage.get(field, 0) for field in ("prompt_tokens", "completion_tokens"))
    if endpoint.key:
        move = replace(move, reason=move.reason.replace(endpoint.key, "[已隐藏]"))
        if move.advice:
            move = replace(move, advice=replace(move.advice,
                reason=move.advice.reason.replace(endpoint.key, "[已隐藏]"),
                alternative=move.advice.alternative.replace(endpoint.key, "[已隐藏]"),
                sequence=tuple(step.replace(endpoint.key, "[已隐藏]") for step in move.advice.sequence)))
    return move, tuple(value if type(value) is int and value >= 0 else 0 for value in tokens)


def test_vision(endpoint):
    image = Image.new("RGB", (128, 128), "white")
    ImageDraw.Draw(image).rectangle((18, 18, 110, 110), fill="blue")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    reply = request_image(endpoint, url, "Respond with only the English name of the colour of the square.",
                          "What colour is the large square?")
    color = reply["choices"][0]["message"]["content"].strip().lower().rstrip(".")
    if color != "blue":
        raise ValueError("图片测试未通过，模型未识别测试图。")


def request_image(endpoint, data_url, instructions, context):
    headers = auth_headers(endpoint)
    # The live loop requires a compact action JSON, not a prose analysis. Bound
    # generated tokens to reduce relay latency while leaving room for all options.
    vision_endpoint = replace(endpoint, max_tokens=min(endpoint.max_tokens, 1400))
    support_key = (endpoint.url, endpoint.model, endpoint.protocol)
    use_low_reasoning = endpoint.protocol in ("chat", "responses") and _LOW_REASONING_SUPPORT.get(support_key, True)
    body = request_body(vision_endpoint, instructions, context, data_url,
                        reasoning_effort="low" if use_low_reasoning else None)
    started = monotonic()
    stage = "等待连接/响应头"
    try:
        for attempt in range(2):
            request = Request(endpoint.url, json.dumps(body, ensure_ascii=False).encode("utf-8"), headers)
            try:
                with build_opener(NoRedirect()).open(request, timeout=25) as response:
                    stage = "读取响应体"
                    output = response.read(1_000_001)
                if use_low_reasoning and ("reasoning_effort" in body or "reasoning" in body):
                    _LOW_REASONING_SUPPORT[support_key] = True
                break
            except HTTPError as exc:
                status = exc.code
                error_body = exc.read(8192).decode("utf-8", errors="replace").casefold()
                exc.close()
                unsupported = any(token in error_body for token in
                                  ("reasoning_effort", "reasoning effort", "unknown parameter", "unsupported parameter"))
                if attempt == 0 and use_low_reasoning and status == 400 and unsupported:
                    _LOW_REASONING_SUPPORT[support_key] = False
                    body = request_body(vision_endpoint, instructions, context, data_url)
                    continue
                if status in (408, 425, 429) or 500 <= status <= 599:
                    raise RetryableVisionError(f"视觉接口暂时不可用（HTTP {status}）。") from None
                hint = {400: "核对模型和图片输入参数", 401: "核对 API Key",
                        403: "核对中转站权限", 404: "核对地址和模型 ID"}.get(status, "核对中转站配置")
                raise ValueError(f"视觉接口 HTTP {status}。{hint}。") from None
    except TimeoutError:
        raise RetryableVisionError(f"视觉接口超时：{stage}，已用 {monotonic() - started:.1f} 秒；单次网络等待上限25秒。") from None
    except (URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        label = f"超时：{stage}，已用 {monotonic() - started:.1f} 秒" if isinstance(reason, TimeoutError) else "网络连接失败"
        raise RetryableVisionError(f"视觉接口{label}。") from None
    if len(output) > 1_000_000:
        raise ValueError("视觉接口响应过大。")
    try:
        reply = normalize_reply(json.loads(output), endpoint.protocol)
        choice = reply["choices"][0]
        if choice.get("finish_reason") == "length":
            raise RetryableVisionError("视觉模型回包被输出上限截断。")
        content = choice["message"]["content"]
    except RetryableVisionError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise RetryableVisionError("视觉接口没有返回可用文本。") from None
    if not isinstance(content, str) or not content.strip():
        raise RetryableVisionError("视觉接口没有返回可用文本。")
    return reply
