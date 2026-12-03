import json
from functools import cache
from threading import Lock

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from .runner import Runner


runner_lock = Lock()


@cache
def make_runner():
    return Runner()


def app():
    with runner_lock:
        return make_runner()


@never_cache
@ensure_csrf_cookie
@require_GET
def index(request):
    return render(request, "index.html")


@never_cache
@require_GET
def state(request):
    runner = app()
    state = runner.snapshot()
    state["live"] = runner.live_snapshot()
    return JsonResponse(state)


@never_cache
@require_POST
def command(request):
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError("请求格式不正确。")
        runner = app()
        runner.command(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求格式不正确。"}, status=400)
    except ValueError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    state = runner.snapshot()
    state["live"] = runner.live_snapshot()
    return JsonResponse(state)
