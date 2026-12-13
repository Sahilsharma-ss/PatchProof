from urllib.parse import urlparse

import requests

ALLOWED_HOSTS = {"images.example.com"}


def fetch_preview(request):
    url = request.args["url"]
    if urlparse(url).hostname not in ALLOWED_HOSTS:
        return {"error": "host not allowed"}
    return requests.get(url, timeout=5).content
