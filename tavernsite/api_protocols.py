"""Small wire-format adapters; credentials never appear in URLs or response errors."""
import base64
import re
from urllib.parse import quote, urlsplit, urlunsplit

PROTOCOLS = {
    "chat": "OpenAI 兼容 · Chat Completions",
    "responses": "OpenAI · Responses",
    "anthropic": "Claude · Messages",
    "gemini": "Gemini · 原生接口",
}


def endpoint_url(raw, model, protocol):
    if protocol not in PROTOCOLS:
        raise ValueError("请选择受支持的 API 协议。")
    parts = urlsplit(raw.strip())
    path = parts.path.rstrip("/")
    suffixes = ("/chat/completions", "/responses", "/messages", "/models")
    if protocol == "gemini":
        path = re.sub(r"/models/[^/]+:generateContent$", "", path)
    else:
        for suffix in suffixes:
            if path.endswith(suffix):
                path = path[:-len(suffix)]
                break
    if protocol == "gemini":
        path = path.removesuffix("/models") or "/v1beta"
        path += "/models/" + quote(model.removeprefix("models/"), safe="-_.") + ":generateContent"
    else:
        path = (path or "/v1") + {"chat": "/chat/completions", "responses": "/responses",
                                  "anthropic": "/messages"}[protocol]
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def base_url(endpoint):
    url = endpoint.url
    if endpoint.protocol == "gemini":
        return url.rsplit("/models/", 1)[0]
    return url.removesuffix({"chat": "/chat/completions", "responses": "/responses",
                            "anthropic": "/messages"}[endpoint.protocol])


def headers(endpoint):
    result = {"Content-Type": "application/json", "Accept": "application/json"}
    if endpoint.protocol == "anthropic":
        result["anthropic-version"] = "2023-06-01"
        if endpoint.key:
            result["x-api-key"] = endpoint.key
    elif endpoint.protocol == "gemini":
        if endpoint.key:
            result["x-goog-api-key"] = endpoint.key
    elif endpoint.key:
        result["Authorization"] = "Bearer " + endpoint.key
    return result


def request_body(endpoint, instructions, context, image=None, reasoning_effort=None):
    protocol = endpoint.protocol
    if protocol == "chat":
        content = context if image is None else [
            {"type": "text", "text": context}, {"type": "image_url", "image_url": {"url": image}}]
        body = {"model": endpoint.model, "stream": False, "max_tokens": endpoint.max_tokens,
                "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": content}]}
        if reasoning_effort in ("minimal", "low", "medium", "high"):
            body["reasoning_effort"] = reasoning_effort
        return body
    if protocol == "responses":
        content = [{"type": "input_text", "text": context}]
        if image is not None:
            content.append({"type": "input_image", "image_url": image})
        body = {"model": endpoint.model, "instructions": instructions, "stream": False,
                "max_output_tokens": endpoint.max_tokens, "store": False,
                "input": [{"role": "user", "content": content}]}
        if reasoning_effort in ("minimal", "low", "medium", "high"):
            body["reasoning"] = {"effort": reasoning_effort}
        return body
    content = [{"type": "text", "text": context}] if protocol == "anthropic" else [{"text": context}]
    if image is not None:
        match = re.fullmatch(r"data:(image/[\w.+-]+);base64,([A-Za-z0-9+/=]+)", image)
        if not match:
            raise ValueError("图片编码无效。")
        base64.b64decode(match[2], validate=True)
        content.append({"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}}
                       if protocol == "anthropic" else {"inlineData": {"mimeType": match[1], "data": match[2]}})
    if protocol == "anthropic":
        return {"model": endpoint.model, "system": instructions, "max_tokens": endpoint.max_tokens,
                "stream": False, "messages": [{"role": "user", "content": content}]}
    return {"systemInstruction": {"parts": [{"text": instructions}]},
            "contents": [{"role": "user", "parts": content}],
            "generationConfig": {"maxOutputTokens": endpoint.max_tokens}}


def normalize_reply(reply, protocol):
    if protocol == "chat":
        return reply
    finish = None
    if protocol == "responses":
        if reply.get("status") == "incomplete":
            finish = "length" if (reply.get("incomplete_details") or {}).get("reason") == "max_output_tokens" else "error"
        elif reply.get("status") not in (None, "completed"):
            raise ValueError("Responses 请求未完成。")
        text = "".join(part.get("text", "") for item in reply.get("output", [])
                       if item.get("type") == "message" for part in item.get("content", [])
                       if part.get("type") == "output_text")
        usage = reply.get("usage") or {}
        tokens = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    elif protocol == "anthropic":
        text = "".join(item.get("text", "") for item in reply.get("content", []) if item.get("type") == "text")
        finish = "length" if reply.get("stop_reason") == "max_tokens" else None
        usage = reply.get("usage") or {}
        tokens = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    else:
        candidates = reply.get("candidates") or []
        if not candidates:
            raise ValueError("Gemini 未返回候选文本。")
        first = candidates[0]
        text = "".join(item.get("text", "") for item in (first.get("content") or {}).get("parts", [])
                       if not item.get("thought"))
        finish = "length" if first.get("finishReason") == "MAX_TOKENS" else None
        usage = reply.get("usageMetadata") or {}
        tokens = usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0)
    if finish == "error":
        raise ValueError("模型请求没有正常完成。")
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}],
            "usage": dict(zip(("prompt_tokens", "completion_tokens"), tokens))}


def model_ids(reply, protocol):
    items = reply.get("models") if protocol == "gemini" else reply.get("data")
    if not isinstance(items, list):
        raise ValueError("接口没有返回可用模型列表，可手动填写模型 ID。")
    values = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if protocol == "gemini" and "generateContent" not in item.get("supportedGenerationMethods", []):
            continue
        label = item.get("name") if protocol == "gemini" else item.get("id")
        if isinstance(label, str) and label.strip():
            values.append(label.removeprefix("models/") if protocol == "gemini" else label)
    return sorted(set(values), key=str.casefold)
