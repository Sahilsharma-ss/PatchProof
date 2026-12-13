import requests


def fetch_preview(request):
    url = request.args["url"]
    return requests.get(url, timeout=5).content
