import os

UPLOAD_DIR = "/srv/uploads"


def download(request):
    name = os.path.basename(request.args["file"])
    with open(os.path.join(UPLOAD_DIR, name), "rb") as fh:
        return fh.read()
