import base64
import pickle


def load_session(request):
    raw = base64.b64decode(request.cookies.get("session", ""))
    return pickle.loads(raw)
