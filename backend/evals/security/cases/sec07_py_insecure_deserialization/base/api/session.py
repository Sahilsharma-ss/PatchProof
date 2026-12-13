import base64
import json


def load_session(request):
    raw = base64.b64decode(request.cookies.get("session", ""))
    return json.loads(raw or b"{}")
