import os

UPLOAD_DIR = "/srv/uploads"


def download(request):
    name = request.args["file"]
    path = os.path.realpath(os.path.join(UPLOAD_DIR, name))
    if not path.startswith(UPLOAD_DIR + os.sep):
        raise PermissionError("outside the upload folder")
    with open(path, "rb") as fh:
        return fh.read()
